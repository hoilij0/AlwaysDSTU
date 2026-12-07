"""Android-контракт с fake async Keystore; никаких секретов/сетевых вызовов пользователя."""

import asyncio
import json
import unittest
from unittest.mock import patch

from mobile_storage import AndroidSessionStore


class FakeKeystore:
    def __init__(self):
        self.values={}
        self.fail=False
        self.delay=0
        self.drop_write=False

    async def get(self,key):
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("PRIVATE-TOKEN-DO-NOT-LOG")
        return self.values.get(key)

    async def set(self,key,value):
        if self.fail:
            raise RuntimeError("PRIVATE-TOKEN-DO-NOT-LOG")
        if not self.drop_write:
            self.values[key]=value


class MobileStorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.backend=FakeKeystore()
        self.store=AndroidSessionStore("https://test.supabase.co",self.backend,asyncio.get_running_loop())
        self.session={"access_token":"test-access","refresh_token":"test-refresh","user_id":"test-user","expires_at":1234}

    async def test_missing_session_and_restart_roundtrip(self):
        self.assertIsNone(await asyncio.to_thread(self.store.load))
        await asyncio.to_thread(self.store.save,self.session)
        reopened=AndroidSessionStore("https://test.supabase.co",self.backend,asyncio.get_running_loop())
        self.assertEqual(await asyncio.to_thread(reopened.load),self.session)
        self.assertEqual(json.loads(self.backend.values[self.store.key]),self.session)

    async def test_projects_never_share_session_key(self):
        await asyncio.to_thread(self.store.save,self.session)
        other=AndroidSessionStore("https://other.supabase.co",self.backend,asyncio.get_running_loop())
        self.assertIsNone(await asyncio.to_thread(other.load))

    async def test_storage_error_is_sanitized_and_does_not_clear_existing_session(self):
        await asyncio.to_thread(self.store.save,self.session)
        before=dict(self.backend.values)
        self.backend.fail=True
        for action in (self.store.load,lambda:self.store.save(self.session)):
            with self.assertRaises(ValueError) as caught:
                await asyncio.to_thread(action)
            self.assertNotIn("PRIVATE-TOKEN",str(caught.exception))
        self.assertEqual(self.backend.values,before)

    async def test_bad_json_and_non_mapping_are_not_treated_as_new_profile(self):
        for raw in ("invalid","[]","null",123):
            self.backend.values[self.store.key]=raw
            with self.assertRaises(ValueError):
                await asyncio.to_thread(self.store.load)
            self.assertEqual(self.backend.values[self.store.key],raw)

    async def test_ui_thread_is_rejected_without_deadlock(self):
        with self.assertRaisesRegex(ValueError,"рабочего потока"):
            self.store.load()
        with self.assertRaises(ValueError):
            self.store.save(self.session)

    async def test_unconfirmed_write_does_not_report_success(self):
        self.backend.drop_write=True
        with self.assertRaises(ValueError):
            await asyncio.to_thread(self.store.save,self.session)

    async def test_timeout_does_not_create_plaintext_fallback(self):
        self.store.timeout=.02
        self.backend.delay=1
        with self.assertRaises(ValueError):
            await asyncio.to_thread(self.store.load)
        self.assertFalse(self.backend.values)
        await asyncio.sleep(0)

    async def test_closed_event_loop_fails_before_submitting_coroutine(self):
        loop=asyncio.new_event_loop()
        loop.close()
        other=AndroidSessionStore("https://test.supabase.co",self.backend,loop)
        with self.assertRaises(ValueError):
            await asyncio.to_thread(other.load)

    async def test_large_or_non_mapping_session_is_rejected(self):
        for payload in (None,[],{"token":"x"*64001}):
            with self.assertRaises(ValueError):
                await asyncio.to_thread(self.store.save,payload)
        self.assertFalse(self.backend.values)

    async def test_android_factory_disables_destructive_auto_reset(self):
        try:
            import flet_secure_storage as fss
        except ImportError:
            self.skipTest("Install flet-secure-storage for factory test")
        from mobile_storage import create_android_store
        with patch.object(fss,"SecureStorage",return_value=self.backend) as factory:
            store=create_android_store("https://test.supabase.co",asyncio.get_running_loop())
        self.assertFalse(factory.call_args.kwargs["android_options"].reset_on_error)
        self.assertIs(store.storage,self.backend)

    async def test_cloud_outbox_and_identity_survive_android_store_restart(self):
        from datetime import date
        from cloud_notes import CloudNotes
        from test_cloud_notes import FakeServer,FakeClient,MemoryStore
        from demo_workspace import create_demo_workspace
        server=FakeServer()
        state=MemoryStore()
        cloud=CloudNotes(FakeClient(server),state,self.store,now=lambda:100)
        await asyncio.to_thread(cloud.initialize)
        workspace=create_demo_workspace(date(2026,12,8))
        workspace.initialize()
        entry=workspace.day_entries()[0]
        months=[entry.lesson_date.replace(day=1)]
        await asyncio.to_thread(cloud.synchronize,"Тест","ВИС32",months)
        profile=cloud.profile_id
        cloud.client.offline=True
        note_id=await asyncio.to_thread(cloud.save_note,"ВИС32",entry,"Офлайн Android")
        operation=dict(cloud.state["outbox"][0])
        store=AndroidSessionStore("https://test.supabase.co",self.backend,asyncio.get_running_loop())
        reopened=CloudNotes(FakeClient(server),state,store,now=lambda:100)
        await asyncio.to_thread(reopened.initialize)
        self.assertEqual(reopened.state["outbox"][0],operation)
        await asyncio.to_thread(reopened.synchronize,"Тест","ВИС32",months)
        self.assertEqual(reopened.profile_id,profile)
        self.assertEqual(reopened.client.signups,0)
        self.assertEqual(server.notes[note_id]["body"],"Офлайн Android")
        self.assertEqual(reopened.pending_count,0)
