"""Fresh Voice paid synchronous media via the existing verified Chat ledger.
No audio/transcript/text persisted in jobs, no provider retry or text routing.
"""
import base64, io, math, time, uuid, wave
from datetime import datetime, timezone
from pathlib import Path
import httpx
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from app import chat_billing
from app.accounts import credits_per_usd
from app.cost_accounting import atomic_bind_job, atomic_settle_job, _snapshot
from app.cost_models import AttemptCostRecord, JobSettlementRecord
from app.models import Job, JobAttempt, Connector
from app.news_ephemeral import admission_lock, NewsError

MAX_SECONDS=60
MAX_WAV=44+MAX_SECONDS*32000
MAX_TEXT=1000

class VoiceError(Exception):
    def __init__(self,status,message):super().__init__(message);self.status=status

def duration(wav):
    if not isinstance(wav,bytes) or not 44<len(wav)<=MAX_WAV:raise VoiceError(400,'Invalid WAV size')
    try:
        with wave.open(io.BytesIO(wav),'rb') as audio:
            if (audio.getnchannels(),audio.getsampwidth(),audio.getframerate(),audio.getcomptype())!=(1,2,16000,'NONE'):raise ValueError()
            n=audio.getnframes()
            if not 1600<=n<=MAX_SECONDS*16000 or len(audio.readframes(n))!=n*2:raise ValueError()
            return n/16000
    except (ValueError,EOFError,wave.Error):raise VoiceError(400,'Invalid mono 16kHz PCM WAV') from None

def google_tts_ready():
    try:
        from google.oauth2.service_account import Credentials
        from google.auth.transport.requests import Request
        return True
    except ImportError:
        return False

def capabilities(s):
    base=bool(s.fresh_voice_enabled and s.fresh_voice_privacy_confirmed and s.fresh_chat_customer_billing and s.fresh_voice_daily_requests>0 and s.fresh_voice_max_request_usd>0)
    return {'stt':bool(base and s.openai_api_key and s.openai_base_url.rstrip('/')=='https://api.openai.com/v1' and s.fresh_voice_stt_usd_per_minute>0),
            'tts':bool(base and s.fresh_voice_google_credentials and Path(s.fresh_voice_google_credentials).is_file() and s.fresh_voice_tts_usd_per_million>0 and google_tts_ready()),
            'max_seconds':MAX_SECONDS,'max_text':MAX_TEXT,'version':1}

def provider_stt(s,wav):
    with httpx.Client(timeout=httpx.Timeout(45,connect=10),follow_redirects=False,trust_env=False) as client:
        r=client.post('https://api.openai.com/v1/audio/transcriptions',headers={'Authorization':'Bearer '+s.openai_api_key},files={'file':('speech.wav',wav,'audio/wav')},data={'model':'gpt-4o-mini-transcribe','language':'cs'})
        r.raise_for_status();text=r.json().get('text')
    if not isinstance(text,str) or not text.strip() or len(text)>12000:raise ValueError('invalid transcript')
    return {'text':text.strip()}

def provider_tts(s,text):
    from google.oauth2.service_account import Credentials
    from google.auth.transport.requests import Request
    cred=Credentials.from_service_account_file(s.fresh_voice_google_credentials,scopes=['https://www.googleapis.com/auth/cloud-platform'])
    cred.refresh(Request())
    with httpx.Client(timeout=httpx.Timeout(45,connect=10),follow_redirects=False,trust_env=False) as client:
        r=client.post('https://texttospeech.googleapis.com/v1/text:synthesize',headers={'Authorization':'Bearer '+cred.token},json={'input':{'text':text},'voice':{'languageCode':'cs-CZ','name':s.fresh_voice_google_voice},'audioConfig':{'audioEncoding':'MP3'}})
        r.raise_for_status();encoded=r.json().get('audioContent','')
    if not isinstance(encoded,str) or len(encoded)>2700000 or not base64.b64decode(encoded,validate=True):raise ValueError('invalid audio')
    return {'audio':encoded,'mime':'audio/mpeg'}

def run(db,s,kind,identity,rid,value):
    if kind not in ('stt','tts') or not capabilities(s).get(kind):raise VoiceError(503,'Voice capability is disabled')
    if not chat_billing.enabled_for(identity,s):raise VoiceError(403,'Verified credit account required')
    if kind=='stt':
        units=duration(value);provider,model='openai','gpt-4o-mini-transcribe';rate=s.fresh_voice_stt_usd_per_minute;cost=units/60*rate;unit='second'
    else:
        if not isinstance(value,str) or not value.strip() or len(value)>MAX_TEXT:raise VoiceError(400,'Invalid speech text')
        # Provider cost is estimated by Unicode characters.
        units=len(value);provider,model='google',s.fresh_voice_google_voice;rate=s.fresh_voice_tts_usd_per_million;cost=units/1000000*rate;unit='character'
    if not math.isfinite(cost):raise VoiceError(422,"Invalid Voice tariff")
    reserve=math.ceil(cost*1000000)/1000000
    if not math.isfinite(reserve) or not 0<reserve<=s.fresh_voice_max_request_usd:raise VoiceError(422,'Voice exceeds request budget')
    # Reuse the cross-process locked admission + existing paid job ID and ledger.
    try:
        with admission_lock(db):
            connector,jid=chat_billing.prepare(db,identity,rid)
            if db.get(Job,jid):raise VoiceError(409,'Voice request already recorded; do not retry automatically')
            now=datetime.now(timezone.utc);day=now.replace(hour=0,minute=0,second=0,microsecond=0)
            daily=db.scalar(select(func.count(Job.id)).where(Job.source=='fresh-voice',Job.created_at>=day))
            active=db.scalar(select(func.count(Job.id)).where(Job.source=='fresh-voice',Job.status.in_(['claimed','running'])))
            if daily>=s.fresh_voice_daily_requests or active>=max(1,min(3,s.fresh_voice_parallel)):raise VoiceError(429,'Voice budget or concurrency limit reached')
            job=Job(id=jid,source='fresh-voice',operation='voice.'+kind,task_type='general',status='claimed',prompt_hash=uuid.uuid4().hex*2,prompt_preview='[temporary voice request]',max_cost_usd=reserve,started_at=now,provider=provider,model_name=model,selected_route_code='voice.'+kind)
            db.add(job)
            try:db.commit()
            except IntegrityError:db.rollback();raise VoiceError(409,'Voice request already recorded') from None
            try:atomic_bind_job(db,jid,db.get(Connector,connector['id']),reserve*credits_per_usd(db))
            except ValueError:
                db.rollback();job=db.get(Job,jid);job.status='failed';job.error='reserve_rejected';job.finished_at=now;db.commit();raise VoiceError(402,'Insufficient credits') from None
            job=db.get(Job,jid);job.status='running';attempt=JobAttempt(job_id=jid,route_code='voice.'+kind,provider=provider,model_name=model);db.add(attempt);db.flush()
            tariff=_snapshot(db,provider,model,'voice',{'unit':unit,'rate':rate},'operator_configured');db.add(AttemptCostRecord(attempt_id=attempt.id,job_id=jid,provider=provider,model_name=model,tariff_version_id=tariff.id,status='started',cost_source='unknown_voice_cost'));db.commit();aid=attempt.id
    except NewsError as exc:raise VoiceError(exc.status,'Voice busy') from None
    output=None;start=time.monotonic()
    try:
        output=provider_stt(s,value) if kind=='stt' else provider_tts(s,value)
        job=db.get(Job,jid);attempt=db.get(JobAttempt,aid);record=db.get(AttemptCostRecord,aid)
        job.status='completed';job.result_validated=True;job.estimated_cost_usd=cost;attempt.status='success';attempt.estimated_cost_usd=cost
        record.cost_usd=cost;record.cost_source='voice_input_configured_tariff'
    except Exception:
        # Provider may bill ambiguous failures; account is not charged for a failed response.
        job=db.get(Job,jid);attempt=db.get(JobAttempt,aid);job.status='failed';job.error='voice_provider_failure';attempt.status='failed';attempt.error='voice_provider_failure';output=None
    job.response_preview='[temporary voice response]';job.finished_at=datetime.now(timezone.utc);attempt.latency_ms=int((time.monotonic()-start)*1000);job.latency_ms=attempt.latency_ms;db.commit()
    try:atomic_settle_job(db,job)
    except Exception:db.rollback();raise VoiceError(502,'Voice settlement not confirmed; inspect account before retry') from None
    settlement=db.get(JobSettlementRecord,jid)
    if output is None or settlement is None:raise VoiceError(502,'Voice unavailable')
    return dict(ok=True,credits_charged=float(settlement.charged_credits),**output)
