import io, os, uuid, wave
import pytest
from app.voice import duration, VoiceError

def wav_bytes():
    buf=io.BytesIO()
    with wave.open(buf,'wb') as w:
        w.setnchannels(1);w.setsampwidth(2);w.setframerate(16000);w.writeframes(b'\0\0'*16000)
    return buf.getvalue()

def test_wav_validation():
    assert duration(wav_bytes())==1
    with pytest.raises(VoiceError):duration(b'invalid')
    with pytest.raises(VoiceError):duration(wav_bytes()[:-2])

def test_voice_paid_ledger_and_privacy(monkeypatch):
    if not os.getenv('DATABASE_URL','').startswith('sqlite:'):pytest.skip('disposable SQLite only')
    import flask_app as api
    from app import voice
    from app.models import CustomerAccount, ExternalIdentity, CreditLedger, Job, JobBilling
    from app.accounts import manually_verify_account, balance
    from sqlalchemy import select
    s=api.settings
    for k,v in dict(fresh_chat_engine_key='voice-test-key',fresh_voice_enabled=True,fresh_voice_privacy_confirmed=True,fresh_chat_customer_billing=True,fresh_chat_customer_billing_fresh_ids='',fresh_voice_stt_usd_per_minute=.06,fresh_voice_max_request_usd=.1,fresh_voice_daily_requests=10,openai_api_key='test',openai_base_url='https://api.openai.com/v1').items():monkeypatch.setattr(s,k,v)
    with api.SessionLocal() as db:
        account=CustomerAccount(email='voice-test@example.test',password_hash='external:test');db.add(account);db.flush();aid=account.id
        db.add(ExternalIdentity(account_id=aid,provider='freshcrackers',external_user_id='89629'))
        db.add(CreditLedger(account_id=aid,delta_credits=1000,entry_type='topup'));db.commit();manually_verify_account(db,aid)
    calls=[]
    def provider(*args):calls.append(True);return {'text':'private transcript'}
    monkeypatch.setattr(voice,'provider_stt',provider)
    import json
    rid=str(uuid.uuid4());identity=json.dumps({'chat_user_id':89629,'fresh_user_id':89629,'account_kind':'central'})
    def payload():return {'request_id':rid,'identity':identity,'audio':(io.BytesIO(wav_bytes()),'speech.wav')}
    client=api.app.test_client();headers={'Authorization':'Bearer voice-test-key'}
    assert client.post('/v1/internal/voice/stt',data=payload()).status_code in (401,403)
    result=client.post('/v1/internal/voice/stt',data=payload(),headers=headers)
    assert result.status_code==200,result.json
    assert result.json['text']=='private transcript' and result.json['credits_charged']>0
    assert client.post('/v1/internal/voice/stt',data=payload(),headers=headers).status_code==409
    assert len(calls)==1
    with api.SessionLocal() as db:
        job=db.scalar(select(Job).where(Job.operation=='voice.stt'))
        assert job.model_name==voice.STT_MODEL
        assert job.prompt_payload is None and job.context_payload is None and job.response_payload is None
        assert 'private transcript' not in job.response_preview
        bill=db.get(JobBilling,job.id);assert bill.account_id==aid and bill.credits_charged>0
        assert balance(db,aid)<1000

def test_optional_google_sdk_gate(monkeypatch,tmp_path):
    from app import voice
    from types import SimpleNamespace
    credentials=tmp_path/'credentials.json';credentials.write_text('{}')
    settings=SimpleNamespace(fresh_voice_enabled=True,fresh_voice_privacy_confirmed=True,fresh_chat_customer_billing=True,fresh_voice_daily_requests=10,fresh_voice_max_request_usd=.1,openai_api_key='test',openai_base_url='https://api.openai.com/v1',fresh_voice_stt_usd_per_minute=.06,fresh_voice_google_credentials=str(credentials),fresh_voice_tts_usd_per_million=4)
    monkeypatch.setattr(voice,'google_tts_ready',lambda:False)
    assert voice.capabilities(settings)['stt'] and not voice.capabilities(settings)['tts']
    monkeypatch.setattr(voice,'google_tts_ready',lambda:True)
    assert voice.capabilities(settings)['tts']

def test_openai_transcription_multipart(monkeypatch):
    from app import voice
    from types import SimpleNamespace
    import httpx
    calls=[]
    def handler(request):
        calls.append(request)
        assert str(request.url)=='https://api.openai.com/v1/audio/transcriptions'
        assert request.headers['authorization']=='Bearer mock-only'
        raw=request.read()
        assert b'name="model"\r\n\r\ngpt-transcribe\r\n' in raw
        assert b'name="languages[]"\r\n\r\ncs\r\n' in raw
        assert b'name="language"' not in raw
        assert b'filename="speech.wav"' in raw
        assert wav_bytes() in raw
        return httpx.Response(200,json={'text':'  Ahoj, tady Fresh Voice.  '})
    real_client=httpx.Client
    monkeypatch.setattr(voice.httpx,'Client',lambda **kw:real_client(transport=httpx.MockTransport(handler),**kw))
    assert voice.provider_stt(SimpleNamespace(openai_api_key='mock-only'),wav_bytes())=={'text':'Ahoj, tady Fresh Voice.'}
    assert len(calls)==1
