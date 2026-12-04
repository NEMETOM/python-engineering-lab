# fixflux/services/fix-gateway/src/fix_gateway/server.py

import socket

from prometheus_client import start_http_server

from fix_gateway.config import settings
from fix_gateway.fix_handler import FixHandler
from fix_gateway.session_manager import SessionManager
from fix_gateway.utils.logger import configure_logging, get_logger
from shared.observability.metrics import (
    fix_messages_parse_errors,
    fix_messages_received,
    fix_reconnect_attempts,
)
from shared.observability.tracing import init_tracer

configure_logging()

logger = get_logger(__name__)

_METRICS_PORT = 8001
_tracer = init_tracer("fix-gateway")


class FixServer:
    def __init__(self):
        self.host = settings.host
        self.port = settings.port
        self.heartbeat_timeout = settings.heartbeat_timeout_seconds
        self.session_manager = SessionManager()
        self.fix_handler = FixHandler(delimiter=settings.fix_delimiter)

    def start(self):
        logger.info(f"starting FIX server {self.host}:{self.port}")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
            server.bind((self.host, self.port))
            server.listen()
            while True:
                conn, addr = server.accept()
                logger.info(f"client connected {addr}")
                self.handle_connection(conn)

    def handle_connection(self, conn):
        sender = None
        conn.settimeout(self.heartbeat_timeout)
        # try/finally rather than cleanup after the with block: anything that
        # escapes the loop must not skip remove_session, or the session and the
        # fix_sessions_active gauge leak.
        try:
            with conn:
                while True:
                    try:
                        data = conn.recv(settings.buffer_size)
                    except TimeoutError:
                        # socket.timeout is TimeoutError as of Python 3.10. No bytes
                        # arrived within heartbeat_timeout_seconds - only an actual
                        # logged-on session can expire; a connection that never sent
                        # Logon just keeps waiting (matches real FIX: the heartbeat
                        # timer only starts once a session exists).
                        if sender and self.session_manager.is_expired(
                            sender, self.heartbeat_timeout
                        ):
                            logger.warning(
                                f"session expired (heartbeat timeout) {sender}"
                            )
                            break
                        continue
                    except ConnectionError as exc:
                        # Reset / broken pipe / abort: the client went away
                        # mid-session. Routine on a network, so treat it as a
                        # disconnect, not a crash of the single accept loop.
                        logger.warning(f"connection lost {sender}: {exc}")
                        break
                    if not data:
                        break
                    try:
                        raw_message = data.decode()
                    except UnicodeDecodeError as exc:
                        # One bad message must not take the whole gateway down
                        # (start() serves clients on one thread). Count it and
                        # keep the session.
                        fix_messages_parse_errors.inc()
                        logger.warning(f"skipping non-UTF-8 message {sender}: {exc}")
                        continue
                    logger.debug(f"received raw FIX {raw_message}")
                    fix_msg = self.fix_handler.parse(raw_message)
                    new_sender, logged_out = self.process_message(fix_msg)
                    sender = new_sender or sender
                    if logged_out:
                        logger.info(f"logout processed, closing connection {sender}")
                        break
        finally:
            if sender:
                self.session_manager.remove_session(sender)
                logger.info(f"client disconnected {sender}")

    def process_message(self, fix_msg: dict) -> tuple[str | None, bool]:
        """Returns (sender_to_track, should_close_connection). Only Logon
        populates sender_to_track (handle_connection's loop needs to know who to
        clean up on TCP close); only Logout sets should_close_connection."""
        if self.fix_handler.is_logon(fix_msg):
            sender = fix_msg.get("49")
            if self.session_manager.get_session(sender):
                fix_reconnect_attempts.inc()
            self.session_manager.create_session(sender)
            fix_messages_received.labels(msg_type="logon").inc()
            logger.info("logon processed")
            return sender, False
        elif self.fix_handler.is_heartbeat(fix_msg):
            sender = fix_msg.get("49")
            self.session_manager.update_heartbeat(sender)
            fix_messages_received.labels(msg_type="heartbeat").inc()
            logger.debug("heartbeat processed")
        elif self.fix_handler.is_logout(fix_msg):
            sender = fix_msg.get("49")
            fix_messages_received.labels(msg_type="logout").inc()
            logger.info("logout processed")
            return sender, True
        elif self.fix_handler.is_new_order(fix_msg):
            sender = fix_msg.get("49")
            # Any inbound message counts as session activity, not just explicit
            # Heartbeat - see config.py's heartbeat_timeout_seconds docstring.
            self.session_manager.update_heartbeat(sender)
            fix_messages_received.labels(msg_type="new_order").inc()
            with _tracer.start_as_current_span("fix-gateway.new_order") as span:
                span.set_attribute("fix.symbol", fix_msg.get("55", ""))
                span.set_attribute("fix.side", fix_msg.get("54", ""))
                span.set_attribute("fix.client_id", fix_msg.get("49", ""))
                logger.info("new order received")
                logger.debug(fix_msg)
        else:
            fix_messages_parse_errors.inc()
            logger.warning(
                f"unrecognized FIX message type: {fix_msg.get('35', 'none')}"
            )
        return None, False


if __name__ == "__main__":
    start_http_server(_METRICS_PORT)
    logger.info(f"metrics server started on :{_METRICS_PORT}")
    server = FixServer()
    server.start()
