"""The audit trail's evidentiary contract: what is hashed, how records chain,
that writes fail closed, and what the verifier does and does not catch.

These tests are the source of truth the legal-counsel persona points at;
keep them in step with engine/audit_logger.py and engine/audit_verifier.py.
"""

import importlib
import json
from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from compliance_service.engine.audit_logger import (
    CHAIN_LOCK_KEY,
    CHAINED_FIELDS,
    HASH_ALG_HMAC,
    HASH_ALG_SHA256,
    AuditLogger,
    KafkaSource,
    chained_checksum,
    legacy_checksum,
    normalize_payload,
)
from compliance_service.engine.audit_verifier import verify_rows

KEY = b"test-audit-key"
T0 = datetime(2026, 12, 1, 9, 30, 0, 123456, tzinfo=UTC)


def _fields(**overrides):
    fields = {
        "event_type": "order_received",
        "client_id": "C1",
        "entity_id": None,
        "entity_type": None,
        "action": "raw_orders_consumed",
        "payload": {"symbol": "EURUSD", "quantity": 100, "price": 1.09},
        "recorded_at": T0,
        "source_topic": "raw_orders",
        "source_partition": 0,
        "source_offset": 42,
        "prev_checksum": None,
        "hash_alg": HASH_ALG_HMAC,
    }
    fields.update(overrides)
    return fields


def _chain(n, key=KEY, alg=HASH_ALG_HMAC, start_prev=None, start_id=1):
    """n correctly chained rows, as the repository would return them."""
    rows, prev = [], start_prev
    for i in range(n):
        row = _fields(
            payload={"seq": i},
            recorded_at=T0 + timedelta(seconds=i),
            source_offset=i,
            prev_checksum=prev,
            hash_alg=alg,
        )
        row["checksum"] = chained_checksum(row, key)
        row["id"] = start_id + i
        rows.append(row)
        prev = row["checksum"]
    return rows


def _legacy(row_id, payload):
    row = {name: None for name in CHAINED_FIELDS}
    row.update(id=row_id, payload=payload, checksum=legacy_checksum(payload))
    row.update(event_type="order_received", action="raw_orders_consumed")
    return row


def _reseal(row, key):
    row["checksum"] = chained_checksum(row, key)


def _kinds(report):
    return [(p.id, p.kind) for p in report.problems]


# ── Checksum ──────────────────────────────────────────────────────────────────


class TestChainedChecksum:
    @pytest.mark.parametrize(
        "name", [n for n in CHAINED_FIELDS if n not in ("hash_alg", "recorded_at")]
    )
    def test_every_field_is_covered(self, name):
        base = _fields()
        changed = _fields(**{name: "tampered"})
        assert chained_checksum(base, KEY) != chained_checksum(changed, KEY)

    def test_recorded_at_is_covered(self):
        later = _fields(recorded_at=T0 + timedelta(microseconds=1))
        assert chained_checksum(_fields(), KEY) != chained_checksum(later, KEY)

    def test_same_instant_in_another_zone_hashes_the_same(self):
        cet = T0.astimezone(timezone(timedelta(hours=1)))
        assert chained_checksum(_fields(recorded_at=cet), KEY) == chained_checksum(
            _fields(), KEY
        )

    @pytest.mark.parametrize("key_a, key_b", [(b"key-one", b"key-two"), (b"k", b"K")])
    def test_hmac_depends_on_the_key(self, key_a, key_b):
        assert chained_checksum(_fields(), key_a) != chained_checksum(_fields(), key_b)

    def test_unkeyed_differs_from_keyed(self):
        unkeyed = _fields(hash_alg=HASH_ALG_SHA256)
        assert chained_checksum(unkeyed, None) != chained_checksum(_fields(), KEY)

    def test_hmac_without_key_is_refused(self):
        with pytest.raises(ValueError, match="AUDIT_HMAC_KEY"):
            chained_checksum(_fields(), None)

    def test_unknown_alg_is_refused(self):
        with pytest.raises(ValueError, match="unknown hash_alg"):
            chained_checksum(_fields(hash_alg="md5"), KEY)

    def test_normalized_payload_round_trips_through_json(self):
        payload = {"ts": T0, "n": 1}
        stored = json.loads(json.dumps(normalize_payload(payload)))
        assert stored == normalize_payload(payload)
        assert stored["ts"] == str(T0)


# ── Writer ────────────────────────────────────────────────────────────────────


def _session(prev_checksum=None):
    session = MagicMock()
    session.execute.return_value.scalar.return_value = prev_checksum
    return session


def _log(session, key=KEY, **kwargs):
    with patch(
        "compliance_service.engine.audit_logger.SessionLocal", return_value=session
    ):
        AuditLogger(key=key).log(
            event_type="order_received",
            action="raw_orders_consumed",
            payload={"symbol": "EURUSD", "quantity": 100},
            client_id="C1",
            **kwargs,
        )
    return session.add.call_args[0][0]


class TestAuditLogger:
    def test_takes_the_chain_lock_before_reading_the_head(self):
        session = _session()
        _log(session)
        lock_call = session.execute.call_args_list[0]
        assert "pg_advisory_xact_lock" in str(lock_call.args[0])
        assert lock_call.args[1] == {"k": CHAIN_LOCK_KEY}

    @pytest.mark.parametrize("prev", [None, "a" * 64])
    def test_links_to_the_current_head(self, prev):
        record = _log(_session(prev_checksum=prev))
        assert record.prev_checksum == prev

    def test_checksum_matches_a_recompute_from_the_stored_columns(self):
        record = _log(_session("b" * 64))
        stored = {name: getattr(record, name) for name in CHAINED_FIELDS}
        assert record.checksum == chained_checksum(stored, KEY)
        assert record.hash_alg == HASH_ALG_HMAC

    def test_without_key_writes_an_unkeyed_chain(self):
        with patch(
            "compliance_service.engine.audit_logger.hmac_key", return_value=None
        ):
            session = _session()
            with patch(
                "compliance_service.engine.audit_logger.SessionLocal",
                return_value=session,
            ):
                AuditLogger().log(event_type="x", action="y", payload={})
        record = session.add.call_args[0][0]
        assert record.hash_alg == HASH_ALG_SHA256
        stored = {name: getattr(record, name) for name in CHAINED_FIELDS}
        assert record.checksum == chained_checksum(stored, None)

    def test_records_kafka_provenance(self):
        record = _log(_session(), source=KafkaSource("validated_orders", 2, 9001))
        assert (record.source_topic, record.source_partition, record.source_offset) == (
            "validated_orders",
            2,
            9001,
        )

    def test_failed_write_is_counted_rolled_back_and_raised(self):
        session = _session()
        session.commit.side_effect = RuntimeError("DB down")
        with (
            patch(
                "compliance_service.engine.audit_logger.audit_write_failures"
            ) as failures,
            pytest.raises(RuntimeError, match="DB down"),
        ):
            _log(session)
        failures.inc.assert_called_once()
        session.rollback.assert_called_once()
        session.close.assert_called_once()


# ── Verifier ──────────────────────────────────────────────────────────────────


class TestVerifier:
    def test_empty_table_is_ok(self):
        report = verify_rows([], KEY)
        assert report.ok and report.rows_checked == 0

    @pytest.mark.parametrize(
        "alg, key", [(HASH_ALG_HMAC, KEY), (HASH_ALG_SHA256, None)]
    )
    def test_intact_chain_is_ok(self, alg, key):
        rows = _chain(5, key=key, alg=alg)
        report = verify_rows(rows, key)
        assert report.ok, _kinds(report)
        assert (report.first_id, report.last_id) == (1, 5)
        assert report.head_checksum == rows[-1]["checksum"]

    def test_legacy_rows_then_chain_is_ok(self):
        legacy = [_legacy(1, {"a": 1}), _legacy(2, {"a": 2})]
        chained = _chain(3, start_prev=legacy[-1]["checksum"], start_id=3)
        report = verify_rows(legacy + chained, KEY)
        assert report.ok, _kinds(report)
        assert (report.legacy_rows, report.keyed_chained_rows) == (2, 3)

    @pytest.mark.parametrize(
        "name", ["payload", "client_id", "action", "source_offset"]
    )
    def test_edited_field_is_a_checksum_mismatch(self, name):
        rows = _chain(4)
        rows[1][name] = "tampered"
        assert _kinds(verify_rows(rows, KEY)) == [(2, "checksum_mismatch")]

    def test_edited_legacy_payload_is_a_checksum_mismatch(self):
        row = _legacy(1, {"a": 1})
        row["payload"] = {"a": 2}
        assert _kinds(verify_rows([row], KEY)) == [(1, "checksum_mismatch")]

    @pytest.mark.parametrize("deleted_index", [1, 2])
    def test_deleted_row_breaks_the_next_link(self, deleted_index):
        rows = _chain(4)
        next_id = rows[deleted_index + 1]["id"]
        del rows[deleted_index]
        assert _kinds(verify_rows(rows, KEY)) == [(next_id, "broken_link")]

    def test_deleted_first_rows_leave_a_missing_predecessor(self):
        rows = _chain(4)[2:]
        assert _kinds(verify_rows(rows, KEY)) == [(3, "predecessor_missing")]

    def test_swapped_rows_break_links(self):
        rows = _chain(4)
        rows[1], rows[2] = rows[2], rows[1]
        kinds = {k for _, k in _kinds(verify_rows(rows, KEY))}
        assert kinds == {"broken_link"}

    def test_edit_resealed_without_the_key_is_caught(self):
        rows = _chain(3)
        rows[1]["payload"] = {"seq": "forged"}
        # Attacker without the key reseals the row as an unkeyed record.
        rows[1]["hash_alg"] = HASH_ALG_SHA256
        _reseal(rows[1], None)
        assert (2, "downgrade") in _kinds(verify_rows(rows, KEY))

    def test_unkeyed_chain_cannot_detect_a_full_reseal(self):
        """The documented limit: without a key, anyone who can write to the
        table can edit a row and recompute every later checksum."""
        rows = _chain(3, key=None, alg=HASH_ALG_SHA256)
        rows[1]["payload"] = {"seq": "forged"}
        _reseal(rows[1], None)
        rows[2]["prev_checksum"] = rows[1]["checksum"]
        _reseal(rows[2], None)
        assert verify_rows(rows, None).ok

    def test_legacy_row_after_chained_rows_is_a_downgrade(self):
        rows = _chain(2) + [_legacy(3, {"a": 1})]
        assert _kinds(verify_rows(rows, KEY)) == [(3, "downgrade")]

    def test_keyed_rows_without_the_key_are_unverifiable(self):
        report = verify_rows(_chain(2), None)
        assert {k for _, k in _kinds(report)} == {"unverifiable"}
        assert not report.ok

    def test_unknown_alg_is_reported(self):
        rows = _chain(1)
        rows[0]["hash_alg"] = "md5"
        assert _kinds(verify_rows(rows, KEY)) == [(1, "unknown_hash_alg")]

    def test_as_dict_is_json_serialisable(self):
        rows = _chain(2)
        rows[0]["payload"] = {"x": 1}
        out = json.loads(json.dumps(verify_rows(rows, KEY).as_dict()))
        assert out["ok"] is False
        assert out["problems"][0] == {
            "id": 1,
            "kind": "checksum_mismatch",
            "detail": "record fields or link altered",
        }


# ── Repository reader and CLI ─────────────────────────────────────────────────


class TestIterAscending:
    def test_reads_in_keyset_batches_until_empty(self):
        from compliance_service.repository.audit_repository import AuditRepository

        def entry(i):
            e = MagicMock()
            e.id = i
            return e

        batches = [[entry(1), entry(2)], [entry(3)], []]
        session = MagicMock()
        q = session.query.return_value.filter.return_value.order_by.return_value
        q.limit.return_value.all.side_effect = batches
        with patch(
            "compliance_service.repository.audit_repository.SessionLocal",
            return_value=session,
        ):
            ids = [r["id"] for r in AuditRepository().iter_ascending(batch_size=2)]
        assert ids == [1, 2, 3]
        assert session.close.call_count == 3


class TestVerifyAuditCli:
    @pytest.mark.parametrize("tamper, code", [(False, 0), (True, 1)])
    def test_exit_code_reflects_the_report(self, tamper, code, capsys):
        from compliance_service import verify_audit

        rows = _chain(3)
        if tamper:
            rows[1]["payload"] = {"seq": "forged"}
        with (
            patch.object(verify_audit, "hmac_key", return_value=KEY),
            patch.object(verify_audit, "AuditRepository") as repo_cls,
        ):
            repo_cls.return_value.iter_ascending.return_value = iter(rows)
            assert verify_audit.main() == code
        assert json.loads(capsys.readouterr().out)["ok"] is (not tamper)


# ── Migrations ────────────────────────────────────────────────────────────────


@pytest.fixture
def migrations():
    """The real module: conftest stubs run_migrations for the API startup."""
    import compliance_service.migrations as module

    real = importlib.reload(module)
    yield real
    real.run_migrations = MagicMock(return_value=[])


def _conn(existing_columns, trigger_exists):
    conn = MagicMock()

    def execute(sql, params=None):
        result = MagicMock()
        sql_text = str(sql)
        if "information_schema.columns" in sql_text:
            result.__iter__.return_value = [(c,) for c in existing_columns]
        elif "pg_trigger" in sql_text:
            result.scalar.return_value = 1 if trigger_exists else None
        return result

    conn.execute.side_effect = execute
    return conn


def _statements(conn):
    return [str(c.args[0]) for c in conn.execute.call_args_list]


class TestMigrations:
    def test_adds_only_missing_columns(self, migrations):
        conn = _conn(["id", "checksum", "prev_checksum", "hash_alg"], True)
        added = migrations.add_chain_columns(conn)
        assert added == ["source_topic", "source_partition", "source_offset"]
        alters = [s for s in _statements(conn) if s.startswith("ALTER TABLE")]
        assert len(alters) == 3

    def test_no_changes_when_up_to_date(self, migrations):
        conn = _conn(list(migrations._NEW_COLUMNS) + ["id"], True)
        assert migrations.add_chain_columns(conn) == []
        assert migrations.ensure_append_only_trigger(conn) is False
        assert not any("CREATE" in s for s in _statements(conn))

    def test_creates_trigger_rejecting_update_and_delete(self, migrations):
        conn = _conn([], False)
        assert migrations.ensure_append_only_trigger(conn) is True
        statements = " ".join(_statements(conn))
        assert "BEFORE UPDATE OR DELETE ON compliance_audit_trail" in statements
        assert "TRUNCATE" not in statements

    def test_run_migrations_locks_and_reports(self, migrations):
        conn = _conn([], False)
        engine = MagicMock()
        engine.begin.return_value.__enter__.return_value = conn
        applied = migrations.run_migrations(engine)
        assert "pg_advisory_xact_lock" in _statements(conn)[0]
        assert len(applied) == len(migrations._NEW_COLUMNS) + 1
        assert applied[-1].endswith("trigger created")
