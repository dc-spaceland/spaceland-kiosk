import datetime as dt
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from zoneinfo import ZoneInfo

import common
import control
import schedule
import update

ZONE=ZoneInfo("America/Chicago")
UTC=dt.timezone.utc

def config(**kwargs):
    return {"enabled":True,"weekday":0,"time":"03:00","auto_reboot":False,
            "revision":"r1","created_at":"2026-01-01T00:00:00+00:00",**kwargs}

class ScheduleTest(unittest.TestCase):
    def test_valid_config(self):
        self.assertEqual(common.validate_schedule(True,"0","03:00",False),
                         {"enabled":True,"weekday":0,"time":"03:00","auto_reboot":False,"include_os":True,"include_app":False})
        for args in ((True,"7","03:00",False),(True,"0","24:00",False),
                     ("yes","0","03:00",False),(True,"0","03:00;reboot",False),
                     (True,"0","03:00","yes")):
            with self.assertRaises(ValueError):
                common.validate_schedule(*args)

    def test_default_and_disabled(self):
        self.assertFalse(common.SCHEDULE_DEFAULT["enabled"])
        self.assertFalse(common.SCHEDULE_DEFAULT["auto_reboot"])
        now=dt.datetime(2026,12,28,3,0,tzinfo=ZONE)
        self.assertIsNone(schedule.due_occurrence(now,config(enabled=False)))

    def test_due_window_and_no_retroactive_schedule(self):
        now=dt.datetime(2026,12,28,3,0,tzinfo=ZONE)
        self.assertEqual(schedule.due_occurrence(now,config())["date"],"2026-12-28")
        self.assertFalse(schedule.due_occurrence(now+dt.timedelta(minutes=30),config())["missed"])
        self.assertTrue(schedule.due_occurrence(now+dt.timedelta(minutes=31),config())["missed"])
        self.assertIsNone(schedule.due_occurrence(now,config(created_at="2026-12-28T09:00:01+00:00")))

    def test_dst_gap_and_fold(self):
        # Spring: nonexistent 02:15 resolves to ~03:00 on the same local day.
        gap=dt.date(2026,3,8)
        self.assertEqual(schedule.valid_local_start(gap,"02:15",ZONE).astimezone(ZONE).hour,3)
        self.assertEqual(schedule.valid_local_start(gap,"02:15",ZONE).astimezone(ZONE).minute,0)
        # Fall: first 01:30 occurrence wins; a repeat cannot be re-claimed.
        day=dt.date(2026,11,1)
        early=dt.datetime.combine(day,dt.time(1,30),tzinfo=ZONE)
        late=early.replace(fold=1)
        cfg=config(weekday=6,time="01:30")
        a=schedule.due_occurrence(early,cfg); b=schedule.due_occurrence(late,cfg)
        self.assertEqual(a["occurrence"],b["occurrence"])
        self.assertFalse(a["missed"])
        self.assertTrue(b["missed"])

    def test_tick_claim_deduplicates(self):
        now=dt.datetime(2026,12,28,3,0,tzinfo=ZONE)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"state.json"
            with patch.multiple(schedule,LOCK=Path(directory)/"lock",SCHEDULE_STATE=path), \
                 patch.object(schedule,"schedule_settings",return_value=config()), \
                 patch.object(schedule,"update_busy",return_value=False), \
                 patch.object(schedule,"reboot_pending",return_value=False), \
                 patch.object(schedule,"queue_update") as queue:
                self.assertEqual(schedule.tick(now),0)
                self.assertEqual(common.read_json(path)["state"],"claimed")
                self.assertEqual(schedule.tick(now+dt.timedelta(minutes=1)),0)
                queue.assert_called_once_with("scheduled","r1:2026-12-28",False,True,False)

    def test_missed_or_busy(self):
        now=dt.datetime(2026,12,28,3,0,tzinfo=ZONE)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"state.json"
            with patch.multiple(schedule,LOCK=Path(directory)/"lock",SCHEDULE_STATE=path), \
                 patch.object(schedule,"schedule_settings",return_value=config()), \
                 patch.object(schedule,"update_busy",return_value=True), \
                 patch.object(schedule,"queue_update") as queue:
                self.assertEqual(schedule.tick(now),0)
                self.assertFalse(path.exists())
                self.assertEqual(schedule.tick(now+dt.timedelta(minutes=31)),0)
                self.assertEqual(common.read_json(path)["state"],"missed")
                queue.assert_not_called()

    def test_schedule_saved_without_restart(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(control,"LOCK",Path(directory)/"lock"), \
             patch.object(control,"update_busy",return_value=False), \
             patch.object(control,"reboot_pending",return_value=False), \
             patch.object(control,"unit_state",return_value="active"), \
             patch.object(control,"schedule_settings",return_value=common.SCHEDULE_DEFAULT), \
             patch.object(control,"atomic_json") as save,patch.object(control,"kioskctl") as restart:
            reply=control.dispatch({"action":"set_schedule","enabled":True,"weekday":"2",
                                    "time":"04:30","auto_reboot":False,"include_os":True,"include_app":False})
            self.assertTrue(reply["ok"])
            self.assertEqual(save.call_args.args[0],control.SCHEDULE)
            self.assertEqual(save.call_args.args[1]["weekday"],2)
            self.assertEqual(save.call_args.args[1]["time"],"04:30")
            restart.assert_not_called()

    def test_legacy_schedule_retains_os_scope(self):
        with patch.object(common,"read_json",return_value={"enabled":True,"weekday":0,"time":"03:00","auto_reboot":False}):
            cfg=common.schedule_settings()
            self.assertTrue(cfg["include_os"])
            self.assertFalse(cfg["include_app"])
        with self.assertRaises(ValueError):
            common.validate_schedule(True,"0","03:00",False,False,False)

    def test_app_only_does_not_auto_reboot(self):
        with patch.object(update.os.path,"exists",return_value=True), patch.object(update,"state"), patch.object(update,"run") as run:
            update.finish({"source":"scheduled","auto_reboot":True,"include_os":False,"include_app":True})
            run.assert_not_called()

    def test_scheduled_app_only_uses_inherited_lock(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(update,"LOCK",Path(directory)/"lock"), \
             patch.object(update,"job_context",return_value={"source":"scheduled","auto_reboot":False,"include_os":False,"include_app":True}), \
             patch.object(update,"updater_available",return_value=True), \
             patch.object(update,"install_packages") as os_update, \
             patch.object(update,"apt") as apt, \
             patch.object(update,"state"), patch.object(update,"finish") as finish, \
             patch.object(update.subprocess,"run") as run:
            self.assertEqual(update.main(),0)
            os_update.assert_not_called()
            apt.assert_not_called()
            self.assertEqual(run.call_args.args[0][:3],["/usr/bin/python3",update.APP_UPDATER,"scheduled"])
            self.assertEqual(run.call_args.kwargs["pass_fds"],(int(run.call_args.args[0][-1]),))
            finish.assert_called_once()

    def test_reboot_opt_in_and_marker(self):
        for source,opt_in,marker,expected in (("manual",True,True,False),("scheduled",False,True,False),
                                              ("scheduled",True,False,False),("scheduled",True,True,True)):
            with self.subTest(source=source,opt_in=opt_in,marker=marker), \
                 patch.object(update.os.path,"exists",return_value=marker), \
                 patch.object(update,"state") as save, patch.object(update,"run") as run:
                update.finish({"source":source,"auto_reboot":opt_in})
                self.assertEqual(run.call_count,int(expected))
                self.assertEqual(save.call_args.args[1],"succeeded")

    def test_scheduled_claim_must_be_current_boot(self):
        info={"state":"queued","source":"scheduled","boot_id":"boot","occurrence":"r1:2026-12-28","auto_reboot":True}
        claim={"state":"claimed","occurrence":"r1:2026-12-28","revision":"r1","date":"2026-12-28"}
        with patch.object(update,"boot_id",return_value="boot"), \
             patch.object(update,"read_json",side_effect=[info,claim]):
            self.assertEqual(update.job_context()["source"],"scheduled")
        with patch.object(update,"boot_id",return_value="different-boot"), \
             patch.object(update,"read_json",side_effect=[info,claim]):
            with self.assertRaises(ValueError):
                update.job_context()

    def test_failed_update_does_not_reboot(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(update,"LOCK",Path(directory)/"lock"), \
             patch.object(update,"job_context",return_value={"source":"scheduled","auto_reboot":True}), \
             patch.object(update,"install_packages",side_effect=subprocess.CalledProcessError(1,["apt-get"])), \
             patch.object(update,"state") as save,patch.object(update,"apt"), \
             patch.object(update,"finish") as finish:
            self.assertEqual(update.main(),1)
            finish.assert_not_called()
            self.assertEqual(save.call_args.args[1],"failed")

if __name__=="__main__":
    unittest.main()
