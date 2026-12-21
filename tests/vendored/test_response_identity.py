# Ported from PostFader tests/test_response_identity.py (Apache-2.0, pinned commit 480bedd1cde98fe272c5e02f66efd7aa83315d0b);
# changes: import paths, ROOT/path constants and skip markers only. See docs/VENDORED.md.
"""Foreign-responder and negotiated downgrade scenarios, with no native ports."""
import unittest
import sys
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from .test_bridge_client_recovery import ScriptedTransport, client_with, ok_result
from fl_studio.bridge.client import BridgeError, BridgeResponseIdentityError, BridgeStaleTargetError

SESSION = 'a'*32
SOURCE = 'b'*64


def reply(*, session=SESSION, source=SOURCE, ping=False, ok=True, alter=None):
    def build(rid, request):
        result = {'pong': True, 'response_identity_version': 1,
                  'session_fingerprint': session, 'bridge_source_sha256': source} if ping else {'observed': True}
        value = {'id': rid, 'ok': ok, 'client_session': request['client_session'],
                 'request_token': request['request_token'], 'response_identity_version': 1,
                 'bridge_session': session, 'bridge_source_sha256': source}
        if ok: value['result'] = result
        else: value['error'] = 'foreign readonly rejection'
        if alter: alter(value)
        return value
    return build


class ResponseIdentityTests(unittest.TestCase):
    def setUp(self):
        from .test_midi_framing import bridge  # was test_readonly (not vendored): same fakefl-backed bridge module
        p = patch.object(bridge, 'BRIDGE_SOURCE_SHA256', SOURCE)
        p.start(); self.addCleanup(p.stop)

    def client(self, *responses, name='tcp'):
        transport = ScriptedTransport(name, requests=list(responses))
        client = client_with(transport)
        self.addCleanup(client.close)
        return client, transport

    def test_matching_read_after_handshake(self):
        for name in ('midi', 'tcp', 'files'):
            with self.subTest(name=name):
                client, transport = self.client(reply(ping=True), reply(), name=name)
                client.ping()
                self.assertTrue(client.call('project.info')['observed'])
                self.assertTrue(client.connection_diagnostics()['response_identity_enforced'])
                self.assertNotIn('target_session', transport.request_calls[0][1])
                self.assertEqual(transport.request_calls[1][1]['target_session'], SESSION)

    def test_foreign_session_or_source_cannot_supply_success_or_rejection(self):
        for session, source in (('c'*32, SOURCE), (SESSION, 'd'*64)):
            for ok in (True, False):
                with self.subTest(session=session, source=source, ok=ok):
                    client, transport = self.client(reply(ping=True), reply(session=session, source=source, ok=ok))
                    client.ping()
                    with self.assertRaises(BridgeResponseIdentityError): client.call('api.candidates')
                    self.assertEqual(len(transport.request_calls), 2)
                    self.assertEqual(transport.close_calls, 1)
                    self.assertEqual(client.connection_diagnostics()['response_identity_conflicts'], 1)

    def test_f40_legacy_responder_refusal_after_modern_ping_is_not_trusted_or_replayed(self):
        def old(rid, req):
            return {'id': rid, 'ok': False, 'client_session': req['client_session'],
                    'request_token': req['request_token'], 'error': 'command prohibited', 'available': ['ping']}
        client, transport = self.client(reply(ping=True), old)
        client.ping()
        with self.assertRaises(BridgeResponseIdentityError): client.call('api.candidates')
        self.assertEqual(len(transport.request_calls), 2)

    def test_mutation_foreign_reply_never_replayed(self):
        client, transport = self.client(reply(ping=True), reply(session='c'*32))
        client.ping()
        with self.assertRaises(BridgeResponseIdentityError):
            client.call('mixer.set_volume', session_fingerprint=SESSION, track=1, value=.5)
        self.assertEqual([r[1]['cmd'] for r in transport.request_calls], ['ping', 'mixer.set_volume'])

    def test_error_from_matching_responder_remains_command_rejection(self):
        client, _ = self.client(reply(ping=True), reply(ok=False))
        client.ping()
        with self.assertRaises(BridgeError) as caught: client.call('project.info')
        self.assertNotIsInstance(caught.exception, BridgeResponseIdentityError)

    def test_handshake_envelope_must_agree_with_ping_result(self):
        def alter(value): value['result']['session_fingerprint'] = 'c'*32
        client, _ = self.client(reply(ping=True, alter=alter))
        with self.assertRaises(BridgeResponseIdentityError): client.ping()

    def test_malformed_or_downgraded_identity_rejected(self):
        for changes in ({'response_identity_version': True}, {'response_identity_version': None},
                        {'bridge_session': 'short'}, {'bridge_source_sha256': 'g'*64}):
            with self.subTest(changes=changes):
                client, _ = self.client(reply(ping=True), reply(alter=lambda v: v.update(changes)))
                client.ping()
                with self.assertRaises(BridgeResponseIdentityError): client.call('project.info')

    def test_legacy_peer_is_explicitly_unbound_until_upgrade(self):
        client, _ = self.client(ok_result(pong=True), ok_result(observed=True))
        client.ping()
        self.assertTrue(client.call('project.info')['observed'])
        self.assertFalse(client.connection_diagnostics()['response_identity_enforced'])

    def test_explicit_valid_new_handshake_can_rebind_after_project_change(self):
        client, transport = self.client(reply(ping=True), reply(ping=True, session='c'*32), reply(session='c'*32))
        client.ping(); client.ping()
        self.assertNotIn('target_session', transport.request_calls[1][1])
        self.assertTrue(client.call('project.info')['observed'])

    def test_ping_source_must_match_envelope(self):
        client, _ = self.client(reply(ping=True, alter=lambda v:v['result'].update(bridge_source_sha256='c'*64)))
        with self.assertRaises(BridgeResponseIdentityError): client.ping()

    def test_partial_metadata_before_binding_is_rejected(self):
        for field in ('bridge_session', 'bridge_source_sha256'):
            def partial(rid, req):
                return dict(id=rid, ok=True, result={}, **{field:SESSION if field=='bridge_session' else SOURCE})
            client, _ = self.client(partial)
            with self.assertRaises(BridgeResponseIdentityError): client.ping()

    def test_malformed_stale_refusal_is_not_trusted(self):
        for changes in ({'version':True}, {'command':'different'}, {'target_session':'c'*32},
                        {'handler_entered':True}):
            def alter(v):
                v['stale_target_session'] = dict(version=1, command='project.info',
                    target_session=SESSION, handler_entered=False, **{})
                v['stale_target_session'].update(changes)
            client, transport = self.client(reply(ping=True), reply(ok=False, alter=alter))
            client.ping()
            with self.assertRaises(BridgeResponseIdentityError): client.call('project.info')
            self.assertEqual(len(transport.request_calls), 2)

    def test_success_with_stale_marker_is_not_accepted(self):
        def alter(v):
            v['stale_target_session'] = dict(version=1, command='project.info',
                target_session=SESSION, handler_entered=False)
        client, transport = self.client(reply(ping=True), reply(ok=True, alter=alter))
        client.ping()
        with self.assertRaises(BridgeResponseIdentityError): client.call('project.info')
        self.assertEqual(len(transport.request_calls), 2)

    def test_no_binding_from_modern_nonping_reply(self):
        client, _ = self.client(reply())
        with self.assertRaises(BridgeResponseIdentityError): client.call('project.info')

    def test_modern_tcp_and_files_require_echoed_request_token(self):
        for name in ('tcp', 'files'):
            with self.subTest(name=name):
                client, transport = self.client(reply(ping=True), reply(alter=lambda v:v.update(request_token='wrong')),
                                               reply(alter=lambda v:v.update(request_token='wrong')), name=name)
                client.ping()
                with self.assertRaises(BridgeError): client.call('project.info')
                self.assertLessEqual(len(transport.request_calls), 3)

    def test_native_wrong_target_is_silent_and_never_enters_handler(self):
        from .test_midi_framing import bridge  # was test_readonly (not vendored): same fakefl-backed bridge module
        handler = Mock(side_effect=AssertionError('foreign instance executed'))
        with patch.dict(bridge.HANDLERS, {'project.info': handler}):
            response = bridge._dispatch({'id': 1, 'cmd': 'project.info', 'args': {},
                                         'target_session': 'f'*32})
        self.assertIsNone(response)
        handler.assert_not_called()

    def test_native_malformed_target_rejected_with_identity_before_handler(self):
        from .test_midi_framing import bridge  # was test_readonly (not vendored): same fakefl-backed bridge module
        handler = Mock(side_effect=AssertionError('invalid target executed'))
        with patch.dict(bridge.HANDLERS, {'project.info': handler}):
            for target in ('bad', True, 'g'*32):
                with self.subTest(target=target):
                    response = bridge._dispatch({'id': 1, 'cmd': 'project.info', 'args': {},
                                                 'target_session': target})
                    self.assertFalse(response['ok'])
                    self.assertEqual(response['bridge_session'], bridge.SESSION_FINGERPRINT)
                    self.assertEqual(response['response_identity_version'], 1)
        handler.assert_not_called()

    def test_native_success_and_rejection_both_identify_runtime(self):
        from .test_midi_framing import bridge  # was test_readonly (not vendored): same fakefl-backed bridge module
        for command in ('ping', 'does.not.exist'):
            with self.subTest(command=command):
                response = bridge._dispatch({'id': 1, 'cmd': command, 'args': {},
                                             'target_session': bridge.SESSION_FINGERPRINT})
                self.assertEqual(response['response_identity_version'], 1)
                self.assertEqual(response['bridge_session'], bridge.SESSION_FINGERPRINT)
                self.assertEqual(response['bridge_source_sha256'], bridge.BRIDGE_SOURCE_SHA256)

    def test_native_pump_does_not_queue_silently_ignored_request(self):
        from .test_midi_framing import bridge  # was test_readonly (not vendored): same fakefl-backed bridge module
        transport = Mock()
        transport.name = 'tcp'
        transport.poll.return_value = [('fixture', {'id': 1, 'cmd': 'ping', 'args': {},
                                                   'target_session': 'f'*32})]
        with patch.object(bridge, '_transport', transport), patch.object(bridge, '_queue') as queue:
            bridge._pump()
        queue.assert_not_called()

    def test_foreign_midi_request_does_not_abandon_jobs_or_pending_replies(self):
        from .test_midi_framing import bridge  # was test_readonly (not vendored): same fakefl-backed bridge module
        transport = Mock()
        transport.name = 'midi'
        transport.poll.return_value = [('fixture', {'id': 1, 'cmd': 'ping', 'args': {},
             'target_session': 'f'*32, 'client_session': 'a'*32, 'request_token': 'a'*32+'-1'})]
        job = Mock()
        with patch.object(bridge, '_transport', transport), patch.object(bridge, '_jobs', [job]), \
                patch.object(bridge, '_queue') as queue:
            bridge._pump()
            self.assertEqual(bridge._jobs, [job])
        job.gen.close.assert_not_called()
        transport.abandon_pending_responses.assert_not_called()
        queue.assert_not_called()

    def test_malformed_target_does_not_abandon_jobs_before_error_reply(self):
        from .test_midi_framing import bridge  # was test_readonly (not vendored): same fakefl-backed bridge module
        transport = Mock()
        transport.name = 'midi'
        transport.poll.return_value = [('fixture', {'id': 1, 'cmd': 'ping', 'args': {},
             'target_session': 'bad', 'client_session': 'a'*32, 'request_token': 'a'*32+'-1'})]
        job = Mock()
        with patch.object(bridge, '_transport', transport), patch.object(bridge, '_jobs', [job]), \
                patch.object(bridge, '_queue') as queue:
            bridge._pump()
            self.assertEqual(bridge._jobs, [job])
        job.gen.close.assert_not_called()
        transport.abandon_pending_responses.assert_not_called()
        self.assertFalse(queue.call_args.args[1]['ok'])


class NativeIdentityIntegrationTests(unittest.TestCase):
    """Real host/pump/dispatch with fake FL APIs; no sockets or native MIDI."""
    def setUp(self):
        from .test_midi_framing import bridge  # was test_readonly (not vendored): same fakefl-backed bridge module
        self.bridge = bridge
        for name, value in [('BRIDGE_SOURCE_SHA256', SOURCE), ('_previous_sessions', []),
                            ('_jobs', []), ('_project_loading', False),
                            ('SESSION_FINGERPRINT', SESSION), ('_project_epoch', 0)]:
            p = patch.object(bridge, name, value)
            p.start(); self.addCleanup(p.stop)
        self.transport = Mock()
        self.transport.name = 'midi'
        self.requests = []
        self.responses = []
        def exchange(rid, req):
            self.requests.append(req)
            self.transport.poll.return_value = [('fixture', req)]
            with patch.object(bridge, '_transport', self.transport), patch.object(bridge, '_queue',
                    side_effect=lambda handle, resp:self.responses.append(resp)):
                bridge._pump()
            if not self.responses:
                raise TimeoutError('silent native endpoint')
            return self.responses.pop(0)
        endpoint = ScriptedTransport('tcp')
        endpoint.request = exchange
        self.client = client_with(endpoint)
        self.addCleanup(self.client.close)

    def test_real_ping_binds_and_addressed_read_runs_through_pump(self):
        self.assertTrue(self.client.ping()['pong'])
        with patch.dict(self.bridge.HANDLERS, {'project.info': lambda a: {'observed':True}}):
            self.assertTrue(self.client.call('project.info')['observed'])
        self.assertNotIn('target_session', self.requests[0])
        self.assertEqual(self.requests[1]['target_session'], SESSION)
        self.assertTrue(self.client.connection_diagnostics()['response_identity_enforced'])

    def test_unstamped_native_ping_and_read_remain_explicitly_unbound(self):
        with patch.object(self.bridge, 'BRIDGE_SOURCE_SHA256', ''):
            value = self.client.ping()
            self.assertEqual(value['bridge_source_sha256'], '')
            self.assertNotIn('response_identity_version', value)
            with patch.dict(self.bridge.HANDLERS, {'project.info':lambda a: {'observed':True}}):
                self.assertTrue(self.client.call('project.info')['observed'])
        self.assertFalse(self.client.connection_diagnostics()['response_identity_enforced'])
        self.assertNotIn('target_session', self.requests[1])

    def test_unstamped_reply_cannot_downgrade_an_already_bound_client(self):
        self.client.ping()
        with patch.object(self.bridge, 'BRIDGE_SOURCE_SHA256', ''):
            with self.assertRaises(BridgeResponseIdentityError): self.client.ping()
        self.assertEqual(len(self.requests), 2)

    def test_old_own_epoch_refused_without_handler_or_replay_then_explicit_rebind(self):
        self.client.ping()
        self.bridge._rotate_project_epoch()
        handler = Mock(side_effect=AssertionError('stale request executed'))
        with patch.dict(self.bridge.HANDLERS, {'project.info': handler}):
            with self.assertRaises(BridgeStaleTargetError): self.client.call('project.info')
        handler.assert_not_called()
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.client.connection_diagnostics()['response_identity_conflicts'], 0)
        self.client.ping()
        self.assertNotIn('target_session', self.requests[2])
        with patch.dict(self.bridge.HANDLERS, {'project.info':lambda a: {'observed':True}}):
            self.assertTrue(self.client.call('project.info')['observed'])

    def test_stale_mixer_request_has_zero_entry_proof_and_preserves_pending_work(self):
        self.client.ping()
        self.bridge._rotate_project_epoch()
        job = Mock()
        self.bridge._jobs.append(job)
        with self.assertRaises(BridgeStaleTargetError) as caught:
            self.client.call('mixer.set_volume', track=1, value=.5)
        proof = caught.exception.mixer_outcome
        self.assertEqual(proof['outcome'], 'not_executed')
        self.assertEqual(proof['original_session'], SESSION)
        self.assertEqual(proof['handler_steps_started'], 0)
        self.assertEqual(self.bridge._jobs, [job])
        job.gen.close.assert_not_called()
        # The initial ping legitimately uses the abandon path. Reset the spy
        # before checking the stale request's separate pre-dispatch path.
        self.assertEqual(self.transport.abandon_pending_responses.call_count, 1)
        self.assertEqual(len(self.requests), 2)

    def test_own_history_bounded_and_foreign_address_still_silent(self):
        for _ in range(30): self.bridge._rotate_project_epoch()
        self.assertEqual(len(self.bridge._previous_sessions), self.bridge.MAX_PREVIOUS_SESSIONS)
        self.assertNotIn(SESSION, self.bridge._previous_sessions)
        self.assertIsNone(self.bridge._dispatch(dict(id=1,cmd='ping',args={},target_session=SESSION)))

    def test_load_start_and_completion_keep_old_address_identifiable(self):
        self.client.ping()
        with patch.object(self.bridge, '_transport', self.transport), \
                patch.object(self.bridge, '_cleanup_active_notes'):
            self.bridge.OnProjectLoad(0)
            self.bridge.OnProjectLoad(100)
        with self.assertRaises(BridgeStaleTargetError): self.client.call('project.info')
        self.client.ping()
        self.assertEqual(len(self.requests), 3)

    def test_pending_job_failure_keeps_origin_identity(self):
        self.client.ping()
        job = self.bridge._Job('fixture', 2, iter(()), 'project.info')
        self.bridge._jobs.append(job)
        with patch.object(self.bridge, '_transport', self.transport), \
                patch.object(self.bridge, '_cleanup_active_notes'), patch.object(self.bridge, '_queue') as queue:
            self.bridge.OnProjectLoad(0)
        self.assertEqual(queue.call_args.args[1]['bridge_session'], SESSION)
        self.assertFalse(queue.call_args.args[1]['ok'])

    def test_advance_pending_old_epoch_keeps_origin_identity(self):
        job = self.bridge._Job('fixture', 2, iter(()), 'project.info')
        self.bridge._jobs.append(job)
        self.bridge._rotate_project_epoch()
        with patch.object(self.bridge, '_queue') as queue:
            self.bridge._advance_jobs()
        self.assertEqual(queue.call_args.args[1]['bridge_session'], SESSION)
        self.assertFalse(queue.call_args.args[1]['ok'])


if __name__ == '__main__': unittest.main()
