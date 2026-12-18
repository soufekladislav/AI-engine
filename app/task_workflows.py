"""Server-owned execution profiles. No new tool permissions or provider calls."""
import json,re,hashlib
from datetime import datetime,timezone
from app.models import RuntimeSetting

PREFIX="task_workflow:"
DEFAULTS={
 "conversation": ("Jednoduchá konverzace",0, "Odpověz přímo, prakticky a přiměřeně stručně. U jednoduchých dotazů nezaváděj administrativu."),
 "lookup": ("Jednoduché hledání",1, "Dodej konkrétní odpověď s datem a zdrojem. Nevyžaduj zbytečné upřesnění."),
 "overview": ("Složitější přehled",3, "Rozliš jednotlivé požadované položky, jednotky a období. Uveď u každé doložené tvrzení a zdroj, tabulku použij pokud pomáhá. Nezaměňuj zmínku o tématu za ověřený údaj. Chybějící údaje označ jednotlivě."),
 "research": ("Vícezdrojová rešerše",4, "Porovnej nezávislé relevantní zdroje, přednostně primární a datované. Rozliš fakta, odvozené výsledky a nejistotu. Vysvětli rozpory. Pokryj zadané otázky a přiznej zbývající mezery."),
 "implementation": ("Realizační úloha",0, "Před významnější realizací ověř dostupné podklady, GitHub, dokumentaci, manifesty a existující komponenty Fresh Library, pokud máš k nim přístup. Nevytvářej duplicity. Identifikuj chybějící informace, závislosti a rizika. Ptej se cíleně jen na chybějící podklady. Navrhni postup a kritéria dokončení; vyčkej na schválení, pokud nebyla realizace odsouhlasena. Dodrž společné standardy a centrální architekturu Fresh Crackers, jsou-li relevantní. Po realizaci otestuj a aktualizuj verze, manifesty, dokumentaci a Issues, pokud máš k těmto úkonům skutečné nástroje a oprávnění. Neoznačuj neověřenou práci za hotovou. Pracuj jako aktivní partner. Nepředstírej přístup ani provedení činností, které neumíš."),
}
RESEARCH=re.compile(r"\b(?:resers\w*|vicezdroj\w*|vice\s+zdroju|hloubkov\w*|podrobn\w+\s+analyz\w*|deep research)\b")
OVERVIEW=re.compile(r"\b(?:tabulk\w*|prehled\w*|srovn\w*|porovnej|porovnani|compare|seznam\w*|vsechny\s+varianty)\b")
REALIZACE=re.compile(r"\b(?:implementuj|zapracuj|oprav|nasad|refaktoruj|dokonci|naprogramuj)\b")

def default(code):
    label,n,guide=DEFAULTS[code]
    return {"code":code,"label":label,"enabled":True,"max_calls":n,"instructions":guide}
def validate(code,value):
    if code not in DEFAULTS or not isinstance(value,dict):raise ValueError("Neznámý postup.")
    d=default(code)
    enabled=value.get("enabled");n=value.get("max_calls");instructions=value.get("instructions")
    if type(enabled) is not bool or type(n) is not int or not 0<=n<=d["max_calls"]:
        raise ValueError("Neplatný limit nebo aktivace.")
    if not isinstance(instructions,str) or not instructions.strip() or len(instructions)>2400:
        raise ValueError("Postup musí obsahovat 1–2400 znaků.")
    return dict(d,enabled=enabled,max_calls=n,instructions=instructions.strip())
def get(db,code):
    row=db.get(RuntimeSetting,PREFIX+code)
    if row:
        try:return validate(code,json.loads(row.value))
        except (ValueError,TypeError):
            # Invalid persisted configuration must not expand the budget.
            return dict(default(code),enabled=False,max_calls=0)
    return default(code)
def all_profiles(db):return [get(db,code) for code in DEFAULTS]
def save(db,code,value):
    v=validate(code,value)
    data=json.dumps({k:v[k] for k in ("enabled","max_calls","instructions")},ensure_ascii=False)
    row=db.get(RuntimeSetting,PREFIX+code)
    if row:row.value=data
    else:db.add(RuntimeSetting(key=PREFIX+code,value=data))
    db.commit()
    return v
def metadata(profile):
    return {"code":profile["code"],"enabled":profile["enabled"],"max_calls":profile["max_calls"],
            "revision":hashlib.sha256(json.dumps(profile,sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:12]}
def choose(db,prompt,plan=None,*,task_type="",operation=""):
    from app.search_tools import fold
    p=fold(prompt)
    if operation=="search.web":code="lookup"
    elif plan and plan.get("wanted"):
        if RESEARCH.search(p):code="research"
        elif OVERVIEW.search(p) or prompt.count(",")>=3:code="overview"
        else:code="lookup"
    elif task_type=="coding" and REALIZACE.search(p):code="implementation"
    else:code="conversation"
    prof=get(db,code)
    # Disabled extended procedure falls back to one existing lookup, not a bypass of web switches.
    if not prof["enabled"] and code in ("overview","research"):prof=get(db,"lookup")
    return prof

def years(text):
    return re.findall(r"\b20\d\d\b",text)
def clean_query(text):
    text=re.sub(r"\b(?:tak bys mel byt trochu nachytreny|uz vis kde hledat|a dohledas mi je|no a pripravis mi|prosim|dohledej mi|najdi mi)\b"," ",text,flags=re.I)
    return " ".join(text.split())
def shorten(text,limit=128):
    text=" ".join(text.split())
    if len(text)<=limit:return text
    part=text[:limit]
    return part.rsplit(" ",1)[0] if " " in part else part
def items_from(prompt):
    # A colon/question followed by a comma-delimited list is stronger evidence
    # than arbitrary prose split into sentences. Do not treat every comma as a task.
    tail=re.split(r"[?:\n]",prompt)[-1].strip()
    if tail.count(",")<2:return []
    items=[]
    for part in tail.split(",")[:12]:
        part=re.sub(r"\s+a\s+další\s+.*$","",part,flags=re.I).strip(" .!?;")
        if 2<=len(part)<=55 and part not in items:items.append(part)
    return items if len(items)>=3 else []

def queries(plan,prompt,history,profile):
    """Bounded lexical decomposition pilot. Never use assistant prose in outbound queries."""
    from app.search_tools import fold,SENSITIVE,PRIVATE_LOOKUP,NO_WEB,FRESH_FACT
    limit=profile["max_calls"] if profile["enabled"] else 0
    q=plan.get("query","")
    if not q or not limit or not plan.get("wanted"):return [],[]
    if plan.get("search_only") or plan.get("target_domain") or plan.get("subject") or limit==1:
        return [q],[]
    items=items_from(prompt)
    # Use the known safe combined query only; no arbitrary older history concatenation.
    anchor=q
    if items:
        before=q.rsplit(prompt,1)[0].strip() if q.endswith(prompt) else ""
        if before:
            # Favour a recent public topical sentence; ignore social filler.
            parts=re.split(r"[.!?]+",before)
            topical=[part for part in parts if len(part.split())>=3]
            anchor=topical[-1] if topical else before
        else:anchor=re.split(r"[?:\n]",prompt)[0]
        anchor=clean_query(fold(anchor))
        anchor=re.sub(r"\b(?:tabulk\w*|s prehledem|priprav\w*|dohledas|dotaz|rekni mi)\b"," ",anchor)
        anchor=" ".join(anchor.split())
        # Preserve a year and location from the latest matching public factual
        # user turn where a broad topic actually overlaps; stop at unsafe topics.
        core=set(re.findall(r"\b[a-z]{4,}\b",anchor))
        for turn in reversed(list(history)[-10:]):
            if not isinstance(turn,dict) or turn.get("role")!="user":continue
            prior=str(turn.get("content",""))[:300]
            f=fold(prior)
            if SENSITIVE.search(f) or PRIVATE_LOOKUP.search(f) or NO_WEB.search(f):break
            if FRESH_FACT.search(f) and core.intersection(re.findall(r"\b[a-z]{4,}\b",f)):
                anchor=clean_query(f)
                break
        if not years(q) and FRESH_FACT.search(anchor):
            anchor+=f" {datetime.now(timezone.utc).year}"
        elif years(q) and not years(anchor):anchor+=" "+years(q)[-1]
        anchor=shorten(anchor,75)
        # Distribute requested entities across at most the configured calls;
        # use every item, not the first 128 characters of the conversation.
        groups_count=max(1,limit-1) if limit>=3 else limit
        size=(len(items)+groups_count-1)//groups_count
        groups=[items[i:i+size] for i in range(0,len(items),size)]
        out=[]
        for group in groups:
            suffix=" ".join(group)
            # Prioritize the requested items over the conversational anchor.
            if len(suffix)>110:suffix=shorten(suffix,110)
            out.append((shorten(anchor,128-len(suffix)-1)+" "+suffix).strip())
    else:
        query=shorten(clean_query(fold(q)),104)
        if not query:return [],[]
        out=[query,shorten(query+" oficiální zdroje údaje")]
        if profile["code"]=="research":out+= [shorten(query+" primární zdroj data"),shorten(query+" nezávislé srovnání")]
    result=[]
    for candidate in out[:limit]:
        f=fold(candidate)
        if candidate and candidate not in result and not (SENSITIVE.search(f) or PRIVATE_LOOKUP.search(f) or NO_WEB.search(f)):
            result.append(candidate)
    return result,items
