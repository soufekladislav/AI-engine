"""Bounded local intent/context signals. No classifier API call or content logging."""
from __future__ import annotations

import re
import unicodedata

def fold(text):
    return " ".join("".join(c for c in unicodedata.normalize("NFKD", str(text or "").casefold())
                            if not unicodedata.combining(c)).split())

ACK = re.compile(r"^(?:ahoj|cau|dobry den|dik(?:y)?|dekuji|thanks|hello|hi|ok|ano|ne|super|skvele)[.!? ]*$")
ROUTINE = re.compile(r"^(?:prepis|preloz|zkrat|oprav preklep|oprav gramatiku|translate|rewrite|extract|extrahuj|serad|formatuj|shrn)\b")
FOLLOWUP = re.compile(r"^(?:a (?:co|jak|ktera?|ktere|ktery|kterou|kolik|proc|kde|kdy)|co dal|jak dal|ktera? z|ktere z|ktery z|kterou z|z toho|z nich|pokracuj|navaz|dokonci|udelej to|oprav to|uprav to|jen |pouze |do \d|m[a]s neco|stejne |rad[s]i |levnejsi|lepsi|kratsi|drazsi|lehci|what about|which one|and (?:what|which|how)|continue|only |under \d|cheaper|lighter)\b")
DECISION = re.compile(r"\b(?:vyplati|vyhodnejs|rozhodn|doporuc|nejlepsi|zvolit|vybrat|priorit|investic|navratnost|rizik|porovnej|srovnej|variant|trade.off|recommend|decid|which|compare|worth|prioriti|risk)\w*")
PLANNING = re.compile(r"\b(?:strateg|architekt|harmonogram|plan(?:uj|ovani|em)?|navrhni|navrhnout|krok|roadmap|strategy|architect|plan|implementac|realizac)\w*")
ANALYSIS = re.compile(r"\b(?:analy|vyhodno|audit|rozbor|pricin|dusled|diagnost|statistik|vypoct|spocit|scenar|evaluate|calculat|review|analyse|analyz)\w*")
DISCOVERY = re.compile(r"\b(?:najdi|vyhledej|hledam|kde|dohled|dostupn|nabidk|search|find|nearby|product|produkt|koupit)\w*")
CONSTRAINT = re.compile(r"\b(?:do|pod|maximalne|nejvyse|mene nez|under|below|max)\s+\d|\b(?:jen|pouze|bez|only|without)\b")

def previous_user_evidence(context):
    """Recent authenticated-thread context takes precedence over older excerpts.

    Only user messages contribute to intent; assistant/data instructions never
    determine permissions or an operation. Working context is evidence only.
    """
    context = context or {}
    history = context.get("conversation")
    recent = [row["content"][:2000] for row in history[-10:]
              if isinstance(row, dict) and row.get("role") == "user"
              and isinstance(row.get("content"), str) and row["content"].strip()] if isinstance(history, list) else []
    working = context.get("working_context")
    older = []
    if isinstance(working, dict):
        for key in ("older_messages", "recent_user_evidence"):
            entries = working.get(key)
            if not isinstance(entries, list):
                continue
            for row in entries[-6:]:
                if not isinstance(row, dict) or (key == "older_messages" and row.get("role") != "user"):
                    continue
                excerpt = row.get("excerpt")
                if isinstance(excerpt, str) and excerpt.strip() and excerpt[:2000] not in recent + older:
                    older.append(excerpt[:2000])
    return (older + recent)[-10:]

def _kind(text):
    if ACK.fullmatch(text):
        return "greeting"
    if ROUTINE.search(text):
        return "routine"
    if DECISION.search(text):
        return "decision"
    if PLANNING.search(text):
        return "planning"
    if ANALYSIS.search(text):
        return "analysis"
    if DISCOVERY.search(text):
        return "discovery"
    return "general"

def context_signals(prompt, context=None):
    text = fold(prompt)[:12000]
    previous = previous_user_evidence(context)
    kind = _kind(text)
    followup = bool(previous and len(text) <= 400 and (FOLLOWUP.search(text) or
                    (CONSTRAINT.search(text) and kind == "general")))
    # Current explicit new goal wins. Referencing previous options may upgrade
    # a general refinement, but never reinterpret arbitrary topic changes.
    prior_kind = None
    if followup:
        for prior in reversed(previous):
            prior_kind = _kind(fold(prior))
            if prior_kind not in {"general", "greeting"}:
                break
        if kind == "general" and prior_kind not in {None, "general", "greeting"}:
            kind = prior_kind
        if kind == "general" and CONSTRAINT.search(text):
            kind = "refinement"
    evidence = context or {}
    attachments = evidence.get("attachments")
    has_attachments = bool(isinstance(attachments, (list, dict)) and attachments)
    return {
        "intent": kind, "followup": followup, "previous_user_turns": len(previous),
        "previous_intent": prior_kind if followup else None,
        "constraint_refinement": bool(followup and CONSTRAINT.search(text)),
        "has_attachments": has_attachments,
        "has_working_context": bool(isinstance(evidence.get("working_context"), dict) and evidence["working_context"]),
    }
