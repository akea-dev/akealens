"""Bounded ONVIF admission with real HTTP and simulated camera subscriptions."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import queue
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import akealens_motion as motion
from akealens.application_log import History
from camera_context import CameraContext
from recorder import webhook


def message(state):
    return (f'<NotificationMessage><Message PropertyOperation="Changed"><Data>'
            f'<SimpleItem Name="IsMotion" Value="{state}"/>'
            f'<SimpleItem Name="IsPeople" Value="{state}"/>'
            '</Data></Message></NotificationMessage>').encode()


class CallbackBurst(unittest.TestCase):
    def test_tcp_backlog_accommodates_parallel_transitions(self):
        self.assertEqual(webhook.CallbackServer.request_queue_size,
                         webhook.MAX_CALLBACKS * webhook.PER_CAMERA)


class CallbackAdmission(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'ONVIF_WEBHOOK_PORT': '0',
                                                  'ONVIF_WEBHOOK_BASE_URL': 'http://127.0.0.1'}))
        self.enterContext(patch.object(motion, '_WEBHOOK_SERVER', None))
        self.enterContext(patch.object(motion, '_WEBHOOK_ROUTES', {}))
        self.enterContext(patch.object(webhook, 'MAX_CALLBACKS', 3))
        self.enterContext(patch.object(webhook, 'PER_CAMERA', 2))
        motion._start_webhook_server()
        self.server = motion._WEBHOOK_SERVER
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.pool = self.enterContext(ThreadPoolExecutor(max_workers=6))

    def register(self, audit):
        ctx = CameraContext('camera', 'localhost', audit_detection=audit, motion_ingress=threading.Lock())
        events = queue.Queue()
        token, _ = motion._register_webhook(ctx, events)
        self.addCleanup(motion._unregister_webhook, token)
        return token, events

    def post(self, token, state='true'):
        with closing(HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)) as conn:
            conn.request('POST', '/onvif/notify/' + token, message(state))
            response = conn.getresponse()
            response.read()
            return response.status

    def check_delivered(self, audit, events, states):
        self.assertEqual(audit.call_count, len(states))
        for call, state in zip(audit.call_args_list, states):
            receipt, found = call.args
            self.assertEqual([item[:2] for item in found], [('ismotion', state), ('ispeople', state)])
            for item in found:
                event = events.get_nowait()
                self.assertIs(event[0], receipt)
                self.assertEqual(event[1:], item)
        self.assertTrue(events.empty())

    def test_saturated_listener_refuses_work_then_recovers(self):
        gate = threading.Event()
        waiting = threading.Barrier(4)

        def hold(receipt, found):
            waiting.wait(timeout=5)
            gate.wait(timeout=5)

        audits = [Mock(side_effect=hold) for _ in range(3)]
        routes = [self.register(audit) for audit in audits]
        other = Mock()
        token, events = self.register(other)
        try:
            accepted = [self.pool.submit(self.post, key) for key, _ in routes]
            waiting.wait(timeout=5)
            with self.assertLogs('akealens', 'WARNING') as warnings:
                self.assertEqual(self.post(token), 503)
                self.assertEqual(self.post(token), 503)
            self.assertEqual(self.server.rejected, 2)
            self.assertEqual(len(warnings.output), 1)
            self.assertNotIn(token, warnings.output[0])
            history = History()
            history.handle(warnings.records[0])
            self.assertEqual(history.page(0)['rows'][0][3:6], ('ONVIF', None, 'Callback capacity reached'))
            other.assert_not_called()
            self.assertTrue(events.empty())
        finally:
            gate.set()
        self.assertEqual([item.result() for item in accepted], [200] * 3)
        for audit, (_, delivery) in zip(audits, routes):
            self.check_delivered(audit, delivery, [True])
        self.assertEqual(self.post(token), 200)
        self.check_delivered(other, events, [True])

    def test_slow_route_leaves_capacity_for_other_cameras(self):
        arrived, release = threading.Event(), threading.Event()

        def slow(receipt, found):
            arrived.set()
            release.wait(timeout=5)

        with patch.object(webhook, 'PER_CAMERA', 1):
            first = Mock(side_effect=slow)
            token, pending = self.register(first)
        second = Mock()
        other, events = self.register(second)
        try:
            active = self.pool.submit(self.post, token)
            self.assertTrue(arrived.wait(3))
            self.assertEqual(self.post(token, 'false'), 503)
            self.assertEqual(self.post(other), 200)
            self.assertEqual(self.post(other, 'false'), 200)
            self.check_delivered(second, events, [True, False])
            unregister = self.pool.submit(motion._unregister_webhook, token)
            self.assertFalse(unregister.done())
        finally:
            release.set()
        self.assertEqual(active.result(), 200)
        unregister.result(timeout=5)
        self.check_delivered(first, pending, [True])
        self.assertEqual(self.post(token), 404)
        fresh = Mock()
        replacement, events = self.register(fresh)
        self.assertEqual(self.post(replacement, 'false'), 200)
        self.check_delivered(fresh, events, [False])

    def test_failed_thread_start_returns_slot(self):
        audit = Mock()
        token, events = self.register(audit)
        with patch.object(ThreadingHTTPServer, 'process_request', side_effect=RuntimeError):
            for size in (1024, 65536, 262144):
                with closing(HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)) as conn:
                    conn.putrequest('POST', '/onvif/notify/' + token)
                    conn.putheader('Content-Length', str(size))
                    conn.endheaders()
                    # The listener can refuse before the body arrives.
                    time.sleep(.005)
                    conn.send(message('true').ljust(size))
                    response = conn.getresponse()
                    self.assertEqual(response.status, 503)
                    self.assertEqual(response.getheader('Retry-After'), '1')
                    response.read()
        self.assertEqual(self.post(token), 200)
        self.check_delivered(audit, events, [True])

    def test_renewal_and_clean_stop_retire_the_route(self):
        stop = threading.Event()
        audit = Mock()
        ctx = CameraContext('camera', 'localhost', audit_detection=audit, motion_sync_enabled=False)
        events = queue.Queue()
        keys = []

        def subscribe(ctx, url):
            keys.append(url.rsplit('/', 1)[1])
            self.assertEqual(self.post(keys[0]), 200)
            return 'subscription'

        def renew(ctx, url):
            stop.set()
            self.assertEqual(self.post(keys[0], 'false'), 200)

        with patch.object(motion, 'SUBSCRIPTION_SECONDS', 45), \
                patch.object(motion, 'subscribe_webhook', side_effect=subscribe), \
                patch.object(motion, 'renew_webhook', side_effect=renew) as renewal, \
                patch.object(motion, 'unsubscribe') as unsubscribe:
            try:
                run = self.pool.submit(motion.onvif_loop, ctx, events, stop)
                run.result(timeout=5)
            finally:
                stop.set()
        renewal.assert_called_once_with(ctx, 'subscription')
        unsubscribe.assert_called_once_with(ctx, 'subscription')
        self.check_delivered(audit, events, [True, False])
        self.assertEqual(self.post(keys[0]), 404)
        self.assertFalse(motion._WEBHOOK_ROUTES)
