# fixflux/services/fix-gateway/tests/unit/test_server.py

import errno
from unittest.mock import MagicMock, patch

import pytest

from fix_gateway.server import FixServer


def test_server_init():

    server = FixServer()

    assert server.host == "0.0.0.0"
    assert server.port == 9878
    assert server.session_manager is not None
    assert server.fix_handler is not None


def test_process_message_logon():

    server = FixServer()
    fix_msg = {"35": "A", "49": "CLIENT1"}

    server.process_message(fix_msg)

    assert server.session_manager.get_session("CLIENT1") is not None


def test_process_message_heartbeat():

    server = FixServer()
    server.session_manager.create_session("CLIENT1")

    fix_msg = {"35": "0", "49": "CLIENT1"}
    server.process_message(fix_msg)

    assert server.session_manager.get_session("CLIENT1") is not None


def test_process_message_new_order():

    server = FixServer()
    fix_msg = {"35": "D", "49": "CLIENT1", "55": "BTCUSD", "54": "1", "44": "50000"}

    server.process_message(fix_msg)  # should not raise


def test_process_message_unknown_type_does_not_raise():

    server = FixServer()
    fix_msg = {"35": "Z", "49": "CLIENT1"}

    server.process_message(fix_msg)  # should not raise


def test_process_message_logon_returns_sender():
    server = FixServer()
    fix_msg = {"35": "A", "49": "CLIENT1"}

    result = server.process_message(fix_msg)

    assert result == ("CLIENT1", False)


def test_process_message_non_logon_returns_none_sender_and_not_closed():
    server = FixServer()

    assert server.process_message({"35": "0", "49": "CLIENT1"}) == (None, False)
    assert server.process_message({"35": "D", "49": "CLIENT1"}) == (None, False)
    assert server.process_message({"35": "Z", "49": "CLIENT1"}) == (None, False)


def test_process_message_logout_returns_sender_and_closes():
    server = FixServer()
    server.session_manager.create_session("CLIENT1")

    result = server.process_message({"35": "5", "49": "CLIENT1"})

    assert result == ("CLIENT1", True)


def test_process_message_new_order_counts_as_heartbeat_activity():
    server = FixServer()
    server.session_manager.create_session("CLIENT1")
    session = server.session_manager.get_session("CLIENT1")
    stale_time = session.last_heartbeat.replace(year=2000)
    session.last_heartbeat = stale_time

    server.process_message(
        {"35": "D", "49": "CLIENT1", "55": "BTCUSD", "54": "1", "44": "50000"}
    )

    assert server.session_manager.get_session("CLIENT1").last_heartbeat != stale_time


def test_handle_connection_reads_and_processes():
    server = FixServer()

    raw = b"35=A|49=CLIENT1|"
    conn = MagicMock()
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    conn.recv.side_effect = [raw, b""]

    server.handle_connection(conn)

    # session is created during logon then removed on TCP close
    assert server.session_manager.get_session("CLIENT1") is None


def test_handle_connection_removes_session_on_disconnect():
    server = FixServer()

    logon = b"35=A|49=CLIENT2|"
    conn = MagicMock()
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    conn.recv.side_effect = [logon, b""]

    server.handle_connection(conn)

    assert server.session_manager.get_session("CLIENT2") is None


def test_handle_connection_empty_data_exits_loop():
    server = FixServer()

    conn = MagicMock()
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    conn.recv.return_value = b""

    server.handle_connection(conn)  # no logon, no session to remove


def test_handle_connection_logout_closes_connection_without_waiting_for_tcp_close():
    server = FixServer()

    logon = b"35=A|49=CLIENT3|"
    logout = b"35=5|49=CLIENT3|"
    conn = MagicMock()
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    conn.recv.side_effect = [logon, logout, b""]

    server.handle_connection(conn)

    assert server.session_manager.get_session("CLIENT3") is None
    # Logout should break the loop immediately - the trailing b"" in side_effect
    # is there only to prove the test would catch it if logout handling failed
    # to stop the loop (call_count would then be 3).
    assert conn.recv.call_count == 2


def test_handle_connection_heartbeat_timeout_expires_session():
    server = FixServer()

    logon = b"35=A|49=CLIENT4|"
    conn = MagicMock()
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    conn.recv.side_effect = [logon, TimeoutError()]
    # Don't sleep in a test to produce a real stale timestamp - the thing under
    # test is handle_connection's wiring to SessionManager.is_expired, not
    # SessionManager's own elapsed-time arithmetic (covered separately in
    # test_session_manager.py).
    server.session_manager.is_expired = MagicMock(return_value=True)

    server.handle_connection(conn)

    assert server.session_manager.get_session("CLIENT4") is None


def test_handle_connection_timeout_before_logon_keeps_waiting():
    server = FixServer()

    conn = MagicMock()
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    conn.recv.side_effect = [TimeoutError(), TimeoutError(), b""]

    server.handle_connection(conn)  # should not raise; no session to clean up

    assert conn.recv.call_count == 3


def test_handle_connection_sets_socket_timeout_to_heartbeat_timeout():
    server = FixServer()

    conn = MagicMock()
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    conn.recv.return_value = b""

    server.handle_connection(conn)

    conn.settimeout.assert_called_once_with(server.heartbeat_timeout)


def _conn(*recv_results):

    conn = MagicMock()
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    conn.recv.side_effect = list(recv_results)
    return conn


_LOGON = b"35=A|49=CLIENT1|"
_LOGOUT = b"35=5|49=CLIENT1|"


def test_start_fails_fast_when_port_is_taken():

    # A gateway that can't bind must crash (compose restarts it, the deploy
    # health check sees it), not limp on without a listening socket.
    server = FixServer()
    with patch("fix_gateway.server.socket.socket") as mock_socket:
        listener = mock_socket.return_value.__enter__.return_value
        listener.bind.side_effect = OSError(errno.EADDRINUSE, "Address already in use")

        with pytest.raises(OSError, match="Address already in use") as exc_info:
            server.start()

    assert exc_info.value.errno == errno.EADDRINUSE
    listener.listen.assert_not_called()
    listener.accept.assert_not_called()


def test_unexpected_error_propagates_but_session_is_cleaned_up():

    # A real bug (not a network event) must still surface, but the finally
    # must remove the session and the with block must close the socket first.
    server = FixServer()
    conn = _conn(_LOGON, b"35=D|49=CLIENT1|55=AAPL|")

    with (
        patch.object(
            server.fix_handler, "is_new_order", side_effect=RuntimeError("boom")
        ),
        pytest.raises(RuntimeError, match="boom"),
    ):
        server.handle_connection(conn)

    assert server.session_manager.get_session("CLIENT1") is None
    conn.__exit__.assert_called_once()


# Regression: cleanup used to run after the with block instead of in a
# finally, and ConnectionError escaped handle_connection. A client dropping
# mid-session leaked its session (and the fix_sessions_active gauge) and
# crashed start()'s single-threaded accept loop.
@pytest.mark.parametrize(
    "error",
    [
        ConnectionResetError(errno.ECONNRESET, "reset by peer"),
        BrokenPipeError(errno.EPIPE, "broken pipe"),
        ConnectionAbortedError(errno.ECONNABORTED, "aborted"),
    ],
    ids=["reset", "broken-pipe", "aborted"],
)
def test_dropped_client_is_a_disconnect_not_a_crash(error):

    server = FixServer()
    conn = _conn(_LOGON, error)

    server.handle_connection(conn)  # must not raise

    assert server.session_manager.get_session("CLIENT1") is None
    conn.__exit__.assert_called_once()


# Regression: data.decode() was unguarded, so one non-UTF-8 byte raised
# UnicodeDecodeError out of handle_connection and took the whole gateway down.
def test_non_utf8_message_is_skipped_not_fatal():

    server = FixServer()
    conn = _conn(_LOGON, b"35=D|55=\xff\xfe|", b"35=0|49=CLIENT1|", _LOGOUT)

    with patch("fix_gateway.server.fix_messages_parse_errors") as parse_errors:
        server.handle_connection(conn)

    parse_errors.inc.assert_called_once()
    # The bad message didn't end the session: the next two were still read.
    assert conn.recv.call_count == 4
    assert server.session_manager.get_session("CLIENT1") is None
