"""Offline regression tests for the vendored local camera transports."""
import asyncio
import json
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))

import requests
from kasa.exceptions import AuthenticationError, KasaException, TimeoutError as KasaTimeout, _ConnectionError
from kasa.httpclient import HttpClient

from akealens.camera_controls import CONTROLS
from akealens.tapo_camera_worker import failure_result, read_setting, run
from akealens.tapo_local import client, klap, tpap
from akealens.tapo_local.errors import (
    AuthenticationFailure, ConnectionFailure, Lockout, ProtocolError, SettingRejected,
    TimeoutFailure, UnsupportedSetting, check_rpc,
)
from akealens.tapo_local.legacy import LegacyTransport

HOST = '192.168.1.2'
INFO = {'device_info': {'basic_info': {'device_model': 'Fixture'}}}
INFO_REPLY = {'result': {'responses': [{'error_code': 0, 'result': INFO}]}}
LEGACY_DISCOVERY = {'error_code': -40413, 'result': {'data': {'encrypt_type': ['3']}}}
TPAP_DISCOVERY = {'result': {'tpap': {'pake': [2], 'user_hash_type': 1}}}
SECRET = 'fixture-only-secret'


def response(body=None, status=200, text=''):
    return Mock(status_code=status, text=text, json=Mock(return_value=body),
                content=json.dumps(body).encode())


class SelectionTests(unittest.TestCase):
    def test_legacy_discovery_avoids_extra_probe(self):
        with patch.object(client.requests, 'get', return_value=response()), \
             patch.object(tpap.requests, 'post', return_value=response(LEGACY_DISCOVERY)) as post, \
             patch.object(LegacyTransport, 'authenticate', new_callable=AsyncMock), \
             patch.object(LegacyTransport, 'send', new_callable=AsyncMock, return_value=INFO_REPLY):
            camera = client.Camera(HOST, 'local', SECRET)
            try:
                self.assertIsInstance(camera.transport, LegacyTransport)
                self.assertTrue(camera.transport.isSecureConnectionCached)
                post.assert_called_once()
            finally:
                camera.close()

    def test_inconclusive_discovery_can_still_select_legacy(self):
        with patch.object(client.requests, 'get', return_value=response()), \
             patch.object(tpap.requests, 'post', side_effect=[response(None), response({'error_code': -1})]) as post, \
             patch.object(LegacyTransport, 'authenticate', new_callable=AsyncMock), \
             patch.object(LegacyTransport, 'send', new_callable=AsyncMock, return_value=INFO_REPLY):
            camera = client.Camera(HOST, 'local', SECRET)
            try:
                self.assertIsInstance(camera.transport, LegacyTransport)
                self.assertIsNone(camera.transport.isSecureConnectionCached)
                self.assertEqual(post.call_count, 2)
            finally:
                camera.close()

    def test_tpap_discovery_reused_including_inconclusive_probe(self):
        for replies, expected, user_hash in (
            ([response(TPAP_DISCOVERY)], 1, tpap.sha256_hex_upper('admin')),
            ([response({'error_code': -40209}), response({'error_code': -40211})], 2, tpap.md5_hex('admin')),
            ([response(None), response({'error_code': -40211})], 2, tpap.md5_hex('admin')),
        ):
            with self.subTest(expected=expected, replies=replies), \
                 patch.object(client.requests, 'get', return_value=response()), \
                 patch.object(tpap.requests, 'post', side_effect=replies) as post, \
                 patch.object(tpap.Tpap, '_loginWith', autospec=True, side_effect=self.login_success) as login, \
                 patch.object(tpap.Tpap, '_roundTrip', return_value=INFO_REPLY):
                camera = client.Camera(HOST, 'local', SECRET)
                try:
                    self.assertIsInstance(camera.transport, tpap.Tpap)
                    self.assertEqual(camera.transport._username(), user_hash)
                    camera.transport.expiresAt = 0
                    camera.call('getDeviceInfo', {})
                    self.assertEqual(login.call_count, 2)
                    self.assertEqual(login.call_args_list[0].args[1], login.call_args_list[1].args[1])
                    self.assertEqual(post.call_count, expected)
                    for c in post.call_args_list:
                        self.assertFalse(c.kwargs['allow_redirects'])
                finally:
                    camera.close()

    @staticmethod
    def login_success(transport, passcode):
        transport.stok = 'mock-token'
        transport.expiresAt = time.time() + 100

    def test_tpap_only_discovers_if_not_already_probed(self):
        with patch.object(tpap, 'discover_tpap', return_value={'pake': [2]}) as discover, \
             patch.object(tpap.Tpap, '_loginWith', autospec=True, side_effect=self.login_success):
            for kwargs in ({}, {'discovery': None}):
                transport = tpap.Tpap(HOST, 443, 'local', SECRET, **kwargs)
                try:
                    asyncio.run(transport.authenticate())
                finally:
                    asyncio.run(transport.close())
            discover.assert_called_once_with(HOST, 443)

    def test_klap_probe_skips_https_discovery(self):
        reply = Mock(authenticate=AsyncMock(), close=AsyncMock(), send=AsyncMock(return_value=INFO_REPLY))
        with patch.object(client.requests, 'get', return_value=response(text='200 OK')), \
             patch.object(client, 'discover_login') as discover, \
             patch.object(klap, 'Klap', return_value=reply) as factory:
            cam = client.Camera(HOST, 'local', SECRET)
            try:
                self.assertTrue(cam.klap)
                factory.assert_called_once_with(HOST, 443, 'local', SECRET)
                discover.assert_not_called()
                self.assertEqual(reply.send.call_args.args[0]['params']['requests'][0]['method'], 'get_device_info')
            finally:
                cam.close()


class RedirectTests(unittest.TestCase):
    def test_initial_probe_and_both_discovery_calls_fail_closed(self):
        redirected = response(status=302, text='200 OK')
        with patch.object(client.requests, 'get', return_value=redirected) as get, \
             patch.object(client, 'discover_login') as discover:
            with self.assertRaises(ProtocolError):
                client.Camera(HOST, 'local', SECRET)
            self.assertFalse(get.call_args.kwargs['allow_redirects'])
            discover.assert_not_called()
        for discover in (tpap.discover_login, tpap.rejects_legacy_login):
            with patch.object(tpap.requests, 'post', return_value=redirected) as post:
                with self.assertRaises(ProtocolError):
                    discover(HOST)
                post.assert_called_once()
                self.assertFalse(post.call_args.kwargs['allow_redirects'])
        redirected.json.assert_not_called()

    def test_legacy_redirect_rejected_without_retry_or_json_parse(self):
        transport = LegacyTransport(HOST, 443, 'local', SECRET, retryStok=False)
        transport.isSecureConnectionCached = False
        redirected = response(status=307)
        transport.session = Mock(request=Mock(return_value=redirected))
        try:
            with self.assertRaises(ProtocolError):
                asyncio.run(transport.authenticate())
            transport.session.request.assert_called_once()
            self.assertFalse(transport.session.request.call_args.kwargs['allow_redirects'])
            redirected.json.assert_not_called()
        finally:
            asyncio.run(transport.close())

    def test_tpap_login_and_encrypted_request_reject_redirect(self):
        transport = tpap.Tpap(HOST, 443, 'local', SECRET, discovery=None)
        transport.key, transport.nonce, transport.seq = b'0'*16, b'0'*12, 1
        redirected = response(status=308)
        try:
            with patch.object(transport.session, 'post', return_value=redirected) as post:
                with self.assertRaises(ProtocolError):
                    transport._postLogin({'sub_method': 'pake_register'})
                with self.assertRaises(ProtocolError):
                    transport._roundTrip(b'{}')
                self.assertEqual(post.call_count, 2)
                for c in post.call_args_list:
                    self.assertFalse(c.kwargs['allow_redirects'])
                redirected.json.assert_not_called()
        finally:
            asyncio.run(transport.close())


class KlapTests(unittest.IsolatedAsyncioTestCase):
    async def test_kasa_uses_redirect_guarded_session(self):
        transport = klap.Klap(HOST, 443, 'local', SECRET)
        transport.config.http_client = klap._http_client()
        self.addAsyncCleanup(transport.close)
        session = transport.config.http_client
        self.assertIs(HttpClient(transport.config).client, session)
        self.assertFalse(session.trust_env)
        trace = session.trace_configs[0]
        for hook in (trace.on_request_redirect, trace.on_request_end):
            self.assertEqual(len(hook), 1)
            for code in (301, 302, 303, 304, 307, 308):
                with self.assertRaises(ProtocolError):
                    await hook[0](session, None, Mock(response=Mock(status=code)))
            await hook[0](session, None, Mock(response=Mock(status=200)))

    async def test_selection_falls_back_only_on_authentication_and_closes_sessions(self):
        for second_error in (None, AuthenticationError(SECRET)):
            transport = klap.Klap(HOST, 443, 'local', SECRET)
            first = Mock(perform_handshake=AsyncMock(side_effect=AuthenticationError(SECRET)), close=AsyncMock())
            second = Mock(perform_handshake=AsyncMock(side_effect=second_error), close=AsyncMock(),
                          send=AsyncMock(return_value=INFO_REPLY))
            sessions = []
            original = klap._http_client
            def create_session():
                session = original()
                sessions.append(session)
                return session
            with patch.object(klap, '_http_client', side_effect=create_session), \
                 patch.object(klap, 'KlapTransport', return_value=first), \
                 patch.object(klap, 'KlapTransportV2', return_value=second):
                try:
                    if second_error:
                        with self.assertRaises(AuthenticationFailure):
                            await transport.authenticate()
                    else:
                        await transport.authenticate()
                        self.assertEqual(await transport.send({'method': 'fixture'}), INFO_REPLY)
                    first.close.assert_awaited_once()
                    self.assertTrue(sessions[0].closed)
                    self.assertEqual(len(sessions), 2)
                finally:
                    await transport.close()
                self.assertTrue(all(s.closed for s in sessions))

    async def test_klap_expired_session_uses_dependency_handshake(self):
        transport = klap.Klap(HOST, 443, 'local', SECRET)
        transport.config.http_client = klap._http_client()
        transport.session = klap.KlapTransport(config=transport.config)
        self.addAsyncCleanup(transport.close)
        underlying = transport.session
        underlying._handshake_done = True
        underlying._session_expire_at = 0
        underlying._encryption_session = Mock(is_signed=Mock(return_value=True),
                                             encrypt=Mock(return_value=(b'fixture', 1)),
                                             decrypt=Mock(return_value=json.dumps(INFO_REPLY)))
        with patch.object(underlying, 'perform_handshake', new_callable=AsyncMock) as handshake, \
             patch.object(underlying._http_client, 'post', new_callable=AsyncMock, return_value=(200, bytes(48))) as post:
            self.assertEqual(await transport.send({'method':'get'}), INFO_REPLY)
            handshake.assert_awaited_once()
            post.assert_awaited_once()
            underlying._encryption_session.is_signed.assert_called_once_with(bytes(48), 1)

    async def test_klap_connection_timeout_and_unknown_failure_do_not_try_v2(self):
        for cause, expected in (
            (_ConnectionError(SECRET), ConnectionFailure),
            (KasaTimeout(SECRET), TimeoutFailure),
            (KasaException(SECRET), ProtocolError),
        ):
            transport = klap.Klap(HOST, 443, 'local', SECRET)
            first = Mock(perform_handshake=AsyncMock(side_effect=cause), close=AsyncMock())
            with patch.object(klap, 'KlapTransport', return_value=first), \
                 patch.object(klap, 'KlapTransportV2') as second:
                try:
                    with self.assertRaises(expected):
                        await transport.authenticate()
                    second.assert_not_called()
                finally:
                    await transport.close()


class SessionAndErrorTests(unittest.TestCase):
    def test_expired_legacy_session_retries_once(self):
        for expires_twice in (False, True):
            transport = LegacyTransport(HOST, 443, 'local', SECRET, retryStok=False)
            def login():
                transport.stok = 'mock-token'
                transport.isSecureConnectionCached = False
            expired = response({'error_code': -40401})
            final = expired if expires_twice else response(INFO_REPLY)
            with patch.object(transport, '_refreshStok', side_effect=login) as auth, \
                 patch.object(transport, '_request', side_effect=[expired, final]) as request, \
                 patch.object(asyncio, 'sleep', new_callable=AsyncMock):
                result = asyncio.run(transport.send({'method': 'get'}))
                self.assertEqual(result, final.json.return_value)
                self.assertEqual(auth.call_count, 2)
                self.assertEqual(request.call_count, 2)
            asyncio.run(transport.close())

    def test_tpap_relogin_reuses_successful_passcode_and_bounded_retry(self):
        transport = tpap.Tpap(HOST, 443, 'local', SECRET, discovery=TPAP_DISCOVERY)
        self.addCleanup(lambda: asyncio.run(transport.close()))
        def login(passcode):
            SelectionTests.login_success(transport, passcode)
        success = Mock(side_effect=login)
        with patch.object(transport, '_loginWith', side_effect=[tpap.TpapError(-40401), None]) as first:
            transport._login()
            self.assertEqual(first.call_count, 2)
        self.assertEqual(transport.passcodeIndex, 1)
        transport._dropSession()
        with patch.object(transport, '_loginWith', side_effect=success) as again, \
             patch.object(transport, '_roundTrip', side_effect=[tpap.TpapError(-40401), INFO_REPLY]) as rpc:
            read = {'method':'multipleRequest', 'params':{'requests':[{'method':'getDeviceInfo'}]}}
            self.assertEqual(transport._sendSync(read), INFO_REPLY)
            self.assertEqual(rpc.call_count, 2)
            self.assertEqual(again.call_count, 2)
            self.assertEqual(again.call_args_list[0].args, again.call_args_list[1].args)
            self.assertEqual(again.call_args.args[0], transport._passcodes()[1])
        with patch.object(transport, '_loginWith', side_effect=success), \
             patch.object(transport, '_roundTrip', side_effect=tpap.TpapError(-40401)) as rpc:
            with self.assertRaises(ProtocolError):
                transport._sendSync(read)
            self.assertEqual(rpc.call_count, 2)

    def test_tpap_ambiguous_rejected_passcodes_not_diagnosed_as_bad_password(self):
        transport = tpap.Tpap(HOST, 443, 'local', SECRET, discovery=None)
        self.addCleanup(lambda: asyncio.run(transport.close()))
        with patch.object(transport, '_loginWith', side_effect=tpap.TpapError(-40401)) as login:
            with self.assertRaises(ProtocolError):
                transport._login()
            self.assertEqual(login.call_count, 2)

    def test_lockout_on_discovery_stops_all_further_probes(self):
        locked = response({'error_code': -40404, 'data': {'sec_left': 37}})
        with patch.object(client.requests, 'get', return_value=response()), \
             patch.object(tpap.requests, 'post', return_value=locked) as post:
            with self.assertRaises(Lockout) as caught:
                client.Camera(HOST, 'local', SECRET)
            self.assertEqual(caught.exception.retry_after, 37)
            post.assert_called_once()

    def test_legacy_login_errors_are_sanitized_and_not_retried(self):
        for reply, expected, delay in (
            ({'error_code': -40411}, AuthenticationFailure, None),
            ({'error_code': -40404, 'data': {'sec_left': '30'}}, Lockout, 30),
            ({'error_code': -40413, 'result': {'data': {'time': 5, 'max_time': 5, 'sec_left': 25}}}, Lockout, 25),
            ({'error_code': -40209, 'detail': SECRET}, ProtocolError, None),
        ):
            transport = LegacyTransport(HOST, 443, 'local', SECRET, retryStok=False)
            transport.isSecureConnectionCached = True
            with patch.object(transport, '_request', return_value=response(reply)) as request:
                with self.assertRaises(expected) as caught:
                    asyncio.run(transport.authenticate())
                self.assertEqual(getattr(caught.exception, 'retry_after', None), delay)
                self.assertNotIn(SECRET, str(caught.exception))
                request.assert_called_once()
            asyncio.run(transport.close())

    def test_tpap_lockout_during_register_stops_passcode_fallback(self):
        transport = tpap.Tpap(HOST, 443, 'local', SECRET, discovery=None)
        self.addCleanup(lambda: asyncio.run(transport.close()))
        with patch.object(transport.session, 'post', return_value=response({
            'error_code': -40404, 'error_info': {'sec_left': '60', 'secret': SECRET},
        })) as post:
            with self.assertRaises(Lockout) as caught:
                transport._login()
            post.assert_called_once()
            self.assertEqual(failure_result(caught.exception), {'error': 'camera_info_lockout', 'retry_after': 60})

    def test_tpap_lockout_during_share_stops_passcode_fallback(self):
        transport = tpap.Tpap(HOST, 443, 'local', SECRET, discovery=None)
        self.addCleanup(lambda: asyncio.run(transport.close()))
        register = response({'result': {'extra_crypt': None}})
        share = response({'error_code': -40401, 'error_info': {'sec_left': 42}})
        with patch.object(transport.session, 'post', side_effect=[register, share]) as post, \
             patch.object(tpap, 'Spake2pClient', return_value=Mock(Xb=b'fixture', user_confirm=b'fixture')), \
             patch.object(tpap, 'apply_extra_crypt', return_value='fixture'):
            with self.assertRaises(Lockout) as caught:
                transport._login()
            self.assertEqual(caught.exception.retry_after, 42)
            self.assertEqual(post.call_count, 2)

    def test_rpc_and_worker_failures_are_not_confused_with_unsupported_settings(self):
        for code, expected in ((-40106, UnsupportedSetting), (-1, SettingRejected),
                               (-40411, AuthenticationFailure), (-40401, ProtocolError),
                               (-1005, ProtocolError), (-40404, Lockout)):
            with self.assertRaises(expected):
                check_rpc({'error_code': code}, setting=True)
        for error, key in (
            (requests.Timeout(SECRET), 'camera_info_timeout'),
            (requests.ConnectionError(SECRET), 'camera_info_connectivity'),
            (ValueError(SECRET), 'camera_info_protocol'),
            (RuntimeError(SECRET), 'camera_info_failed'),
            (AuthenticationFailure(), 'camera_info_auth_failed'),
        ):
            self.assertEqual(failure_result(error), {'error': key})
        for delay in (True, 0, -1, 'oops'+SECRET, 10**30, 1.5):
            self.assertEqual(failure_result(Lockout(delay)), {'error': 'camera_info_lockout'})


class CacheTests(unittest.TestCase):
    def test_audio_compound_and_aliases_invalidated_before_live_readback(self):
        cam = client.Camera.__new__(client.Camera)
        cam.cache = {}
        cam.klap = False
        microphone = CONTROLS['mic_volume']
        mute = CONTROLS['mic_mute']
        speaker = CONTROLS['speaker_volume']
        def compound(vol):
            return {'audio_config': {'microphone': {'volume': vol, 'mute': 'off'}, 'speaker': {'volume': 34}}}
        cam.call = Mock(side_effect=[
            SettingRejected(), compound(20), SettingRejected(), None, SettingRejected(), compound(57),
        ])
        self.assertEqual(cam.read(microphone)['volume'], 20)
        self.assertEqual(cam.read(mute)['mute'], 'off')
        self.assertEqual(cam.read(speaker)['volume'], 34)
        self.assertEqual(cam.call.call_count, 3)
        self.assertEqual(set(cam.cache), {('getAudioConfig', 'microphone'), ('getAudioConfig', 'speaker'), 'getAudioConfig'})
        cam.write(microphone, {'volume': '57'})
        self.assertEqual(cam.cache, {})
        self.assertEqual(cam.read(microphone)['volume'], 57)
        self.assertEqual(cam.call.call_count, 6)

    def test_audio_does_not_fallback_after_authentication_or_network_failure(self):
        for exc in (AuthenticationFailure(), Lockout(10), requests.Timeout(SECRET)):
            cam = client.Camera.__new__(client.Camera)
            cam.cache = {}
            cam.call = Mock(side_effect=exc)
            with self.assertRaises(type(exc)):
                cam.read(CONTROLS['mic_volume'])
            cam.call.assert_called_once()

    def test_optional_top_level_rejection_is_not_a_failed_authentication(self):
        cam = client.Camera.__new__(client.Camera)
        cam.cache = {}
        cam.loop = asyncio.new_event_loop()
        cam.transport = Mock(send=AsyncMock(return_value={'error_code': -1}), close=AsyncMock())
        self.addCleanup(cam.close)
        self.assertIsNone(read_setting(cam, 'pet'))
        with self.assertRaises(ProtocolError):
            cam.call('getDeviceInfo', {})
        cam.transport.send.return_value = {'error_code': -40401}
        with self.assertRaises(ProtocolError):
            read_setting(cam, 'person')
        cam.transport.send.return_value = {'error_code': -40404, 'data': {'sec_left': 20}}
        with self.assertRaises(Lockout):
            read_setting(cam, 'person')

    def test_read_after_write_uses_fresh_camera_value_and_handles_normalization(self):
        # The real cache is used here, rather than a worker-level read/write mock.
        cam = client.Camera.__new__(client.Camera)
        cam.cache = {}
        cam.klap = False
        cam.basicInfo = INFO
        cam.close = Mock()
        calls = []
        sensitivity = 50
        def rpc(method, params):
            nonlocal sensitivity
            calls.append(method)
            if method == 'getDetectionConfig':
                return {'motion_detection': {'motion_det': {'enabled': 'on', 'digital_sensitivity': str(sensitivity)}}}
            if method == 'setDetectionConfig':
                sensitivity = 80
                return {}
            raise UnsupportedSetting()
        cam.call = Mock(side_effect=rpc)
        data = run({'host': HOST, 'user': 'local', 'password': SECRET, 'kind': 'motion',
                    'enabled': True, 'sensitivity': 100}, Mock(return_value=cam))
        self.assertEqual(data['message'], 'camera_info_unverified')
        self.assertEqual(data['motion']['sensitivity'], 80)
        self.assertEqual(calls.count('getDetectionConfig'), 2)
        cam.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
