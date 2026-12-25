import hashlib, secrets, time

def authenticate_fixture(db, sess, uid):
    sid, token = secrets.token_hex(16), secrets.token_urlsafe(32)
    db.create_login_session(db.user_by_id(uid), hashlib.sha256(token.encode()).hexdigest(),sid,False,'test browser',time.time())
    sess.update(sid=sid,session_token=token,csrf='test')
