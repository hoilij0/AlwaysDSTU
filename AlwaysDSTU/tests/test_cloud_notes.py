"""Отказоустойчивость клиента без сети, реальных аккаунтов и заметок пользователя."""

import copy
import tempfile
import unittest
from dataclasses import replace
from datetime import date
from uuid import uuid4

from cloud_api import CloudApiError
from cloud_notes import CloudNotes, lesson_key
from cloud_storage import WindowsSessionStore
from demo_workspace import create_demo_workspace


class MemoryStore:
    def __init__(self):
        self.payload = None
        self.fail = False

    def load(self):
        return copy.deepcopy(self.payload)

    def save(self, payload):
        if self.fail:
            raise OSError("Тест: хранилище недоступно")
        self.payload = copy.deepcopy(payload)


class FakeServer:
    def __init__(self):
        self.profiles, self.devices, self.notes, self.operations, self.codes = {}, {}, {}, {}, {}


class FakeClient:
    def __init__(self, server):
        self.server = server
        self.offline = False
        self.signups = 0
        self.refreshes = 0
        self.lose_reply = None
        self.bad_list = None
        self.refresh_denied = False

    def check_network(self):
        if self.offline:
            raise CloudApiError("Тест: нет сети")

    def sign_in_anonymously(self):
        self.check_network()
        self.signups += 1
        user = str(uuid4())
        return dict(user={"id": user}, access_token="token:" + user, refresh_token=user, expires_at=10000)

    def refresh_session(self, token):
        self.check_network()
        self.refreshes += 1
        if self.refresh_denied:
            raise CloudApiError("Тест: сессия отозвана", status=401)
        return dict(user={"id": token}, access_token="token:" + token, refresh_token=token, expires_at=20000)

    def rpc(self, name, parameters=None, *, access_token=None):
        self.check_network()
        s, p, user = self.server, parameters or {}, access_token.removeprefix("token:")
        if name == "cloud_bootstrap_profile":
            if user not in s.devices:
                profile = str(uuid4())
                s.devices[user] = profile
                s.profiles[profile] = p["p_nickname"]
            profile = s.devices[user]
            result = dict(profile_id=profile, nickname=s.profiles[profile])
        elif name == "cloud_set_nickname":
            profile = s.devices[user]
            s.profiles[profile] = p["p_nickname"]
            result = dict(profile_id=profile, nickname=s.profiles[profile])
        elif name == "cloud_create_pair_code":
            code = uuid4().hex
            s.codes[code] = [s.devices[user], None]
            result = dict(code=code, expires_at="2026-12-07T10:00:00+00:00")
        elif name == "cloud_redeem_pair_code":
            pair = s.codes.get(p["p_code"])
            if pair is None or pair[1] not in (None, user):
                result = dict(ok=False, code="invalid_pair_code")
            elif any(n["owner_profile_id"] == s.devices[user] for n in s.notes.values()) and pair[0] != s.devices[user]:
                result = dict(ok=False, code="device_profile_not_empty")
            else:
                s.devices[user] = pair[0]
                pair[1] = user
                result = dict(ok=True, profile_id=pair[0], nickname=s.profiles[pair[0]])
        elif name == "cloud_list_notes":
            result = self.bad_list if self.bad_list is not None else [n for n in s.notes.values()
                if n["group_name"] == p["p_group_name"] and n["lesson_date"][:7] == p["p_month"][:7]]
        elif name == "cloud_put_note":
            op = (s.devices[user], p["p_operation_id"])
            if op in s.operations:
                old_payload, result = s.operations[op]
                if old_payload != p:
                    raise AssertionError("Повтор запроса с изменённым payload")
            else:
                note = s.notes.get(p["p_note_id"])
                if note and note["owner_profile_id"] != s.devices[user]:
                    result = dict(ok=False, code="forbidden")
                elif note and note["revision"] != p["p_expected_revision"]:
                    result = dict(ok=False, code="conflict", note=note)
                elif note and note["deleted"]:
                    result = dict(ok=False, code="deleted", note=note)
                elif note is None and (p["p_expected_revision"] or p["p_deleted"]):
                    result = dict(ok=False, code="not_found")
                else:
                    note = dict(id=p["p_note_id"], owner_profile_id=s.devices[user],
                        lesson_key=p["p_lesson_key"], group_name=p["p_group_name"], lesson_date=p["p_lesson_date"],
                        lesson_start=p["p_lesson_start"], subject=p["p_subject"], body=p["p_body"],
                        deleted=p["p_deleted"], revision=p["p_expected_revision"] + 1, author_name=s.profiles[s.devices[user]])
                    s.notes[note["id"]] = note
                    result = dict(ok=True, note=note)
                    s.operations[op] = copy.deepcopy((p, result))
        else:
            raise AssertionError(name)
        if self.lose_reply == name:
            self.lose_reply = None
            raise CloudApiError("Тест: сервер выполнил запрос, но ответ потерян")
        return copy.deepcopy(result)


class CloudNotesTests(unittest.TestCase):
    def setUp(self):
        self.server = FakeServer()
        workspace = create_demo_workspace(date(2026, 12, 7))
        workspace.initialize()
        self.entry = workspace.day_entries()[0]
        self.month = self.entry.lesson_date.replace(day=1)
        self.a = self.device()

    def device(self, store=None, secrets=None):
        service = CloudNotes(FakeClient(self.server), store or MemoryStore(), secrets or MemoryStore(), now=lambda: 100)
        service.initialize()
        return service

    def sync(self, service):
        return service.synchronize("Студент", "ВИС32", [self.month])

    def linked(self):
        self.sync(self.a)
        code = self.a.create_pair_code("Студент")["code"]
        b = self.device()
        b.redeem_pair_code(code, "Второй ПК")
        self.sync(b)
        return b

    def test_initialization_does_not_create_account_and_offline_first_connection_does_not_reset(self):
        self.assertEqual(self.a.client.signups, 0)
        self.a.client.offline = True
        with self.assertRaises(CloudApiError):
            self.sync(self.a)
        self.assertIsNone(self.a.profile_id)
        self.assertIsNone(self.a.secrets.payload)

    def test_stable_key_ignores_local_ids_room_teacher_and_normalizes_text(self):
        other = replace(self.entry, lesson_id=999999, room="новая", teacher="новый", subject="  " + self.entry.subject.upper() + " ")
        self.assertEqual(lesson_key("ВИС32", self.entry), lesson_key(" вис32 ", other))
        self.assertNotEqual(lesson_key("ВИС32", self.entry), lesson_key("ВИС33", other))

    def test_offline_edits_survive_restart_and_upload_in_order(self):
        self.sync(self.a)
        self.a.client.offline = True
        note_id = self.a.save_note("ВИС32", self.entry, "Первый текст")
        self.a.save_note("ВИС32", self.entry, "Исправленный текст", note_id)
        self.assertEqual(self.a.pending_count, 2)
        reopened = self.device(self.a.store, self.a.secrets)
        self.assertEqual(reopened.notes_for("ВИС32", self.entry)[0]["body"], "Исправленный текст")
        self.sync(reopened)
        self.assertEqual(self.server.notes[note_id]["revision"], 2)
        self.assertEqual(self.server.notes[note_id]["body"], "Исправленный текст")
        self.assertEqual(reopened.pending_count, 0)
        self.assertEqual(reopened.client.signups, 0)

    def test_lost_ack_retries_exact_operation_without_duplicate_and_keeps_later_edit(self):
        self.sync(self.a)
        note_id = self.a.save_note("ВИС32", self.entry, "Первый текст")
        operation = copy.deepcopy(self.a.state["outbox"][0])
        self.a.client.lose_reply = "cloud_put_note"
        with self.assertRaises(CloudApiError):
            self.sync(self.a)
        self.assertEqual(self.a.state["outbox"][0], operation)
        self.a.save_note("ВИС32", self.entry, "Второй текст", note_id)
        reopened = self.device(self.a.store, self.a.secrets)
        self.sync(reopened)
        self.assertEqual(len(self.server.notes), 1)
        self.assertEqual(self.server.notes[note_id]["revision"], 2)
        self.assertEqual(reopened.pending_count, 0)

    def test_shared_read_only_for_other_author_and_multiple_notes_per_lesson(self):
        self.sync(self.a)
        note_id = self.a.save_note("ВИС32", self.entry, "Автор А")
        self.a.save_note("ВИС32", self.entry, "Вторая заметка А")
        self.sync(self.a)
        b = self.device()
        self.sync(b)
        self.assertEqual(len(b.notes_for("ВИС32", self.entry)), 2)
        with self.assertRaises(ValueError):
            b.save_note("ВИС32", self.entry, "Подмена", note_id)
        b.save_note("ВИС32", self.entry, "Автор Б")
        self.sync(b)
        self.sync(self.a)
        self.assertEqual(len(self.a.notes_for("ВИС32", self.entry)), 3)

    def test_conflict_keeps_both_versions_and_can_create_separate_copy(self):
        b = self.linked()
        note_id = self.a.save_note("ВИС32", self.entry, "Исходный")
        self.sync(self.a)
        self.sync(b)
        self.a.save_note("ВИС32", self.entry, "Правка ПК", note_id)
        b.save_note("ВИС32", self.entry, "Правка телефона", note_id)
        self.sync(self.a)
        self.sync(b)
        self.assertEqual(b.conflict_count, 1)
        conflict = b.state["conflicts"][note_id]
        self.assertEqual(conflict["local"]["body"], "Правка телефона")
        self.assertEqual(conflict["remote"]["body"], "Правка ПК")
        with self.assertRaises(ValueError):
            b.save_note("ВИС32", self.entry, "Ещё", note_id)
        b.resolve(note_id, keep_local_copy=True)
        self.sync(b)
        self.sync(self.a)
        self.assertEqual({n["body"] for n in self.a.notes_for("ВИС32", self.entry)}, {"Правка ПК", "Правка телефона"})
        self.assertEqual(b.conflict_count, 0)

    def test_conflict_server_choice_discards_all_dependent_local_operations(self):
        b = self.linked()
        note_id = self.a.save_note("ВИС32", self.entry, "Исходный")
        self.sync(self.a)
        self.sync(b)
        self.a.save_note("ВИС32", self.entry, "Серверный", note_id)
        b.save_note("ВИС32", self.entry, "Локальный 1", note_id)
        b.save_note("ВИС32", self.entry, "Локальный 2", note_id)
        self.sync(self.a)
        self.sync(b)
        b.resolve(note_id, keep_local_copy=False)
        self.assertEqual(b.pending_count, 0)
        self.assertEqual(b.notes_for("ВИС32", self.entry)[0]["body"], "Серверный")

    def test_delete_is_tombstone_and_other_device_loses_visible_note(self):
        b = self.linked()
        note_id = self.a.save_note("ВИС32", self.entry, "Будет удалена")
        self.sync(self.a)
        self.sync(b)
        self.a.save_note("ВИС32", self.entry, "", note_id, deleted=True)
        self.sync(self.a)
        self.sync(b)
        self.assertEqual(b.notes_for("ВИС32", self.entry), [])
        self.assertTrue(b.state["notes"][note_id]["deleted"])
        with self.assertRaises(ValueError):
            b.save_note("ВИС32", self.entry, "Восстановление", note_id)

    def test_remote_delete_vs_local_edit_becomes_visible_conflict(self):
        b = self.linked()
        note_id = self.a.save_note("ВИС32", self.entry, "Исходный")
        self.sync(self.a)
        self.sync(b)
        b.save_note("ВИС32", self.entry, "Локальный", note_id)
        self.a.save_note("ВИС32", self.entry, "", note_id, deleted=True)
        self.sync(self.a)
        self.sync(b)
        self.assertTrue(b.state["conflicts"][note_id]["remote"]["deleted"])
        self.assertEqual(b.notes_for("ВИС32", self.entry)[0]["body"], "Локальный")

    def test_pairing_with_unsent_changes_is_rejected_without_erasing(self):
        self.sync(self.a)
        self.a.save_note("ВИС32", self.entry, "Неотправленная")
        old = copy.deepcopy(self.a.state)
        with self.assertRaises(ValueError):
            self.a.redeem_pair_code("a" * 32, "Ник")
        self.assertEqual(self.a.state, old)

    def test_lost_pair_response_recovers_after_restart_with_same_session(self):
        self.sync(self.a)
        code = self.a.create_pair_code("Студент")["code"]
        b = self.device()
        b.client.lose_reply = "cloud_redeem_pair_code"
        with self.assertRaises(CloudApiError):
            b.redeem_pair_code(code, "Второй ПК")
        self.assertEqual(b.session["pair_code"], code)
        reopened = self.device(b.store, b.secrets)
        self.sync(reopened)
        self.assertEqual(reopened.profile_id, self.a.profile_id)
        self.assertNotIn("pair_code", reopened.session)
        self.assertEqual(reopened.client.signups, 0)

    def test_invalid_pair_does_not_poison_future_sync(self):
        self.sync(self.a)
        with self.assertRaises(ValueError):
            self.a.redeem_pair_code("a" * 32, "Ник")
        self.assertNotIn("pair_code", self.a.session)
        self.sync(self.a)

    def test_revoked_session_never_creates_new_identity(self):
        self.sync(self.a)
        self.a.session["expires_at"] = 0
        self.a.client.refresh_denied = True
        with self.assertRaises(CloudApiError):
            self.sync(self.a)
        self.assertEqual(self.a.client.signups, 1)
        self.assertEqual(self.a.profile_id, self.a.store.payload["profile_id"])

    def test_refresh_rotates_session_and_does_not_change_profile(self):
        self.sync(self.a)
        profile = self.a.profile_id
        self.a.session["expires_at"] = 0
        self.sync(self.a)
        self.assertEqual(self.a.client.refreshes, 1)
        self.assertEqual(self.a.profile_id, profile)

    def test_nickname_change_is_queued_offline_and_not_overwritten_by_stale_bootstrap(self):
        b = self.linked()
        self.a.request_nickname("Новое имя")
        self.sync(self.a)
        self.sync(b)
        self.assertEqual(b.nickname, "Новое имя")

    def test_cache_survives_invalid_or_wrong_group_snapshot(self):
        self.sync(self.a)
        note_id = self.a.save_note("ВИС32", self.entry, "Не стирать")
        self.sync(self.a)
        for invalid in ([{}], [dict(self.server.notes[note_id], group_name="Другая группа")], {"not": "list"}):
            self.a.client.bad_list = invalid
            with self.assertRaises(CloudApiError):
                self.sync(self.a)
            self.assertEqual(self.a.notes_for("ВИС32", self.entry)[0]["body"], "Не стирать")

    def test_disk_error_does_not_claim_success_or_change_visible_text(self):
        self.sync(self.a)
        old = copy.deepcopy(self.a.state)
        self.a.store.fail = True
        with self.assertRaises(OSError):
            self.a.save_note("ВИС32", self.entry, "Не удалось сохранить")
        self.assertEqual(self.a.state, old)

    def test_missing_secret_does_not_silently_replace_profile(self):
        self.sync(self.a)
        self.a.secrets.payload = None
        with self.assertRaises(ValueError):
            self.device(self.a.store, self.a.secrets)

    def test_body_limit_and_no_upload_of_legacy_note(self):
        self.sync(self.a)
        self.assertEqual(self.server.notes, {})
        self.assertEqual(self.a.notes_for("ВИС32", self.entry), [])
        for body in ("", " ", "x" * 20001):
            with self.assertRaises(ValueError):
                self.a.save_note("ВИС32", self.entry, body)

    def test_windows_session_is_encrypted_and_reopens(self):
        import os
        if os.name != "nt":
            self.skipTest("Windows DPAPI only")
        with tempfile.TemporaryDirectory() as directory:
            store = WindowsSessionStore("https://test.supabase.co", directory)
            payload = dict(access_token="test-private-access", refresh_token="test-private-refresh")
            store.save(payload)
            self.assertNotIn(b"test-private", store.path.read_bytes())
            self.assertEqual(store.load(), payload)
            store.save(dict(payload, pair_code="test-pair"))
            self.assertEqual(store.load()["pair_code"], "test-pair")


if __name__ == "__main__":
    unittest.main()
