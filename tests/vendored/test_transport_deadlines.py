# Ported from PostFader tests/test_transport_deadlines.py (Apache-2.0, pinned commit 480bedd1cde98fe272c5e02f66efd7aa83315d0b);
# changes: import paths, ROOT/path constants and skip markers only. See docs/VENDORED.md.
"""Bounded TCP requests against a real local slow sender; never contacts FL."""
from pathlib import Path
import json
import socket
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from fl_studio.bridge import client as bridge


class TcpDeadlineTests(unittest.TestCase):
    def test_real_tcp_drip_cannot_extend_request_deadline(self):
        listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen(1)
        listener.settimeout(2)
        stop=threading.Event()
        def serve():
            try:
                connection,_=listener.accept()
                with connection:
                    connection.settimeout(2);connection.recv(65536)
                    for byte in b'{"id":1,"ok":true,"result":{"slow":"abcdef"}}\n':
                        if stop.wait(.03):break
                        connection.sendall(bytes([byte]))
            except OSError:
                pass
        thread=threading.Thread(target=serve,daemon=True);thread.start()
        transport=bridge._TcpTransport('127.0.0.1',listener.getsockname()[1],.12)
        try:
            self.assertTrue(transport.available())
            started=time.monotonic()
            with self.assertRaisesRegex(TimeoutError,'deadline'):
                transport.request(1,{'id':1,'cmd':'ping'})
            self.assertLess(time.monotonic()-started,.7)
            self.assertIsNone(transport.sock)
        finally:
            stop.set();transport.close();listener.close();thread.join(timeout=3)

    def test_send_time_and_abandoned_replies_consume_same_budget(self):
        clock=[0.0];sock=Mock();timeouts=[]
        def send(_):clock[0]+=.7
        sock.sendall.side_effect=send
        sock.settimeout.side_effect=timeouts.append
        transport=bridge._TcpTransport('unused',0,1);transport.sock=sock
        transport.buf=b'{"id":99}\n'+b'{"id":1,"ok":true}\n'
        with patch.object(bridge.time,'monotonic',side_effect=lambda:clock[0]):
            result=transport.request(1,{'id':1})
        self.assertTrue(result['ok'])
        self.assertEqual(timeouts[0],1)
        self.assertAlmostEqual(timeouts[1],.3)
        sock.recv.assert_not_called()

    def test_send_that_uses_budget_is_not_followed_by_recv_or_success(self):
        clock=[0.0];sock=Mock()
        sock.sendall.side_effect=lambda _:clock.__setitem__(0,2)
        transport=bridge._TcpTransport('unused',0,1);transport.sock=sock
        transport.buf=b'{"id":1,"ok":true}\n'
        with patch.object(bridge.time,'monotonic',side_effect=lambda:clock[0]):
            with self.assertRaises(TimeoutError):transport.request(1,{'id':1})
        sock.recv.assert_not_called();sock.close.assert_called_once()

    def test_complete_reply_still_returns_normally(self):
        transport=bridge._TcpTransport('unused',0,1);transport.sock=Mock()
        transport.sock.recv.return_value=json.dumps({'id':1,'ok':True,'result':{}}).encode()+b'\n'
        self.assertTrue(transport.request(1,{'id':1})['ok'])

    def test_connect_uses_remaining_request_budget(self):
        sock=Mock();sock.recv.return_value=b'{"id":1,"ok":true}\n'
        transport=bridge._TcpTransport('unused',0,.25)
        with patch.object(bridge.socket,'create_connection',return_value=sock) as connect:
            self.assertTrue(transport.request(1,{'id':1})['ok'])
        self.assertGreater(connect.call_args.kwargs['timeout'],0)
        self.assertLessEqual(connect.call_args.kwargs['timeout'],.25)


if __name__=='__main__':unittest.main()
