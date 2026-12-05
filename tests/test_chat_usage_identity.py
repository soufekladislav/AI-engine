from app.chat_usage import identity_keys

def test_local_identity_and_legacy():
    assert identity_keys({'chat_user_id':7,'fresh_user_id':None,'account_kind':'local'}) == ('chat:7','local')
    assert identity_keys({'chat_user_id':8,'fresh_user_id':22}) == ('chat:8','22')
    assert identity_keys({'chat_user_id':7,'fresh_user_id':None}) is None
    assert identity_keys({'chat_user_id':7,'fresh_user_id':'local'}) is None
    assert identity_keys({'chat_user_id':0,'fresh_user_id':22}) is None
