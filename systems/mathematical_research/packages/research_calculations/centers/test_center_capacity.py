"""Check admission against live resource observations without allocating jet rows."""
from __future__ import annotations

import errno
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if __package__:
    from . import center_capacity as cc
else:
    import center_capacity as cc


class CenterCapacity(unittest.TestCase):
    plan = (b"{}", "1"*64, 3, 4)
    ram, disk = cc.cost(plan)

    def setUp(self):
        self.limits = dict(guest=40*self.ram, cgroup=20*self.ram)
        self.space = SimpleNamespace(free=40*self.disk)
        observations = patch.object(cc.guest_capacity, "limits", side_effect=lambda: self.limits.copy())
        storage = patch.object(cc.shutil, "disk_usage", return_value=self.space)
        for item in (observations, storage):
            item.start()
            self.addCleanup(item.stop)

    def test_forecast_uses_per_process_address_and_aggregate_group(self):
        self.limits["addressSpace"] = self.ram
        estimate = cc.estimate([self.plan]*21, ".")
        self.assertEqual(estimate["initialCenters"], 20)
        self.assertEqual(estimate["initialMemoryBytes"], self.ram*20)
        self.assertEqual(estimate["allCentersScratchBytes"], self.disk*21)
        self.assertEqual(estimate["limitingResource"], "memory")
        self.assertEqual(cc.capacity([self.plan]*20, {}, "."), 20)
        self.limits["addressSpace"] -= 1
        self.assertEqual(cc.capacity([self.plan], {}, "."), 0)

    def test_mixed_pattern_and_schedule_sizes(self):
        bigger = (self.plan[0]*6, self.plan[1], 256, 9000)
        ram, disk = cc.cost(bigger)
        self.assertGreater(ram, self.ram)
        self.assertGreater(disk, self.disk)
        self.limits["guest"] = 2*self.ram
        data = cc.estimate([self.plan, bigger, self.plan], ".")
        self.assertEqual(data["initialCenters"], 1)
        self.assertEqual(data["largestCenterScratchBytes"], disk)
        self.assertEqual(data["allCentersMemoryBytes"], ram + 2*self.ram)
        self.limits["guest"] = ram + 2*self.ram
        self.assertIsNone(cc.estimate([self.plan, bigger, self.plan], ".")["limitingResource"])

    def test_allow_for_active_and_account_for_its_existing_charge(self):
        self.limits["guest"] = self.ram + 4096
        with patch.object(cc, "live_private_bytes", return_value=0):
            self.assertEqual(cc.capacity([self.plan], {1: self.plan}, "."), 0)
        with patch.object(cc, "live_private_bytes", return_value=self.ram*5):
            self.assertEqual(cc.capacity([self.plan]*2, {1: self.plan}, "."), 1)
        self.assertEqual(cc.capacity([self.plan], {}, "."), 1)

    def test_guest_disk_pressure_is_distinct(self):
        self.space.free = self.disk
        self.assertEqual(cc.estimate([self.plan]*2, ".")["limitingResource"], "disk")
        with patch.object(cc, "live_private_bytes", return_value=0):
            self.assertEqual(cc.capacity([self.plan], {1: self.plan}, "."), 0)
        self.space.free -= 1
        with self.assertRaises(OSError) as exc:
            cc.capacity([self.plan], {}, ".")
        self.assertEqual(exc.exception.errno, errno.ENOSPC)

    def test_complete_batches_with_many_patterns_or_many_signed_terms(self):
        with (patch.object(cc.os, "sched_getaffinity", return_value=set(range(128))),
              patch.object(cc.geo, "batch_method", return_value="folded-fused")):
            for patterns, terms, peak in ((1024, 364484, 3933306880), (8192, 8192, 6491996160)):
                ram, _ = cc.cost((b"", self.plan[1], patterns, terms))
                self.assertGreaterEqual(ram, peak)

    def test_compact_prices_output_and_schedule_without_expanded_selectors(self):
        terms = 364484
        memory, disk = cc.cost((b"", "", terms, terms))
        self.assertGreater(memory, cc.SINGLE + terms*cc.ROW)
        self.assertLess(memory, cc.SINGLE + 2*terms*cc.ROW)
        self.assertGreater(disk, 2*cc.MATRIX + terms*cc.ROW)
        self.assertLess(memory, terms*cc.SELECTORS)
        self.assertLess(disk, terms*cc.SELECTORS)


if __name__ == "__main__":
    unittest.main()
