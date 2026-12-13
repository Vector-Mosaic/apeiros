"""Staging checks for the immutable eight-curve block container."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import multiprocessing
import os
from pathlib import Path
import stat
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

import block_groups as groups


def example(i):
    name = f"-7.3.primes.{2+i}.{3+i}.block"
    header = b'{"test":' + str(i).encode() + b'}\n'
    body = bytes([i])*(8192*i)
    return name,sha256(header+body).digest()+header,body


def private(path, raw):
    path.write_bytes(raw)
    path.chmod(0o600)


class BlockGroupsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def open(self, writable=False, count=10):
        return groups.BlockGroups(self.root,max_blocks=count,writable=writable)

    def test_naturally_waiting_writes(self):
        writer = self.open(True)
        jobs = [example(i) for i in range(6)]
        first,second,queued,release,finish = (Event() for _ in range(5))
        wait,sync = writer._gate.wait,os.fsync
        order = []

        def waiting():
            if len(writer._pending)==len(jobs)-1:
                queued.set()
            return wait()

        def syncing(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                order.append("directory")
                entered,leave = (first,release) if not first.is_set() else (second,finish)
                entered.set()
                self.assertTrue(leave.wait(10))
            else:
                order.append("file")
            sync(fd)

        with patch.object(writer._gate,"wait",waiting), patch.object(os,"fsync",syncing), \
                ThreadPoolExecutor(len(jobs)) as pool:
            lead = pool.submit(writer.publish,*jobs[0])
            try:
                self.assertTrue(first.wait(10))
                self.assertFalse(lead.done())
                self.assertFalse(writer.contains(jobs[0][0]))
                others = [pool.submit(writer.publish,*j) for j in jobs[1:]]
                self.assertTrue(queued.wait(10))
                for j in jobs[:2]:
                    with self.assertRaisesRegex(ValueError,"duplicate"):
                        writer.publish(*j)
                release.set()
                self.assertTrue(second.wait(10))
                lead.result(timeout=10)
                self.assertFalse(any(f.done() for f in others))
                self.assertEqual(len(writer),1)
                self.assertEqual(writer.read(jobs[0][0]),jobs[0][1]+jobs[0][2])
            finally:
                release.set()
                finish.set()
            for task in others:
                task.result(timeout=10)
        self.assertEqual(order,["file","directory"]*2)
        self.assertEqual(writer.packs,2)
        self.assertEqual(len(list(self.root.iterdir())),2)
        for view in writer,self.open():
            self.assertEqual(len(view),len(jobs))
            for name,header,body in jobs:
                self.assertTrue(view.contains(name))
                self.assertEqual(view.read(name),header+body)

    def test_publication_failure_wakes_waiters(self):
        writer = self.open(True)
        entered,queued = Event(),Event()
        wait = writer._gate.wait

        def waiting():
            queued.set()
            return wait()

        def fail(fd):
            entered.set()
            self.assertTrue(queued.wait(10))
            raise OSError("sync failed")

        with patch.object(writer._gate,"wait",waiting), patch.object(os,"fsync",fail), \
                ThreadPoolExecutor(2) as pool:
            first = pool.submit(writer.publish,*example(0))
            self.assertTrue(entered.wait(10))
            second = pool.submit(writer.publish,*example(1))
            with self.assertRaisesRegex(OSError,"sync failed"):
                first.result(timeout=10)
            with self.assertRaisesRegex(RuntimeError,"reopen"):
                second.result(timeout=10)
        self.assertEqual(list(self.root.iterdir()),[])
        with self.assertRaisesRegex(RuntimeError,"reopen"):
            writer.publish(*example(2))
        self.assertEqual(len(self.open()),0)

    def test_interruption_after_rename_and_subset_resume(self):
        sync = os.fsync
        def fail(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError("directory sync failed")
            sync(fd)
        with patch.object(os,"fsync",fail), self.assertRaisesRegex(OSError,"directory sync failed"):
            self.open(True).publish(*example(1))
        # One complete pack survived. An unrenamed partial file from
        # an interrupted write cannot contribute any checkpoint.
        private(self.root/("."+32*"0"+".pending"),b"truncated")
        resumed = self.open(True,count=2)
        self.assertTrue(resumed.contains(example(1)[0]))
        self.assertFalse(resumed.contains(example(0)[0]))
        with self.assertRaisesRegex(ValueError,"duplicate"):
            resumed.publish(*example(1))
        resumed.publish(*example(0))
        with self.assertRaisesRegex(ValueError,"planned"):
            resumed.publish(*example(2))
        with self.assertRaisesRegex(ValueError,"directory size"):
            self.open(count=1)
        reader = self.open(count=2)
        with self.assertRaisesRegex(ValueError,"read-only"):
            reader.publish(*example(2))
        # The forked audit can use the pinned offsets without another scan.
        def child():
            for i in (0,1):
                name,header,body = example(i)
                self.assertEqual(reader.read(name),header+body)
        with patch.object(os,"scandir",side_effect=AssertionError("unexpected rescan")):
            proc = multiprocessing.get_context("fork").Process(target=child)
            proc.start()
            proc.join(10)
            if proc.is_alive():
                proc.terminate()
                proc.join()
            self.assertEqual(proc.exitcode,0)

    def test_names_and_private_members(self):
        writer = self.open(True)
        _,header,body = example(0)
        for bad in ("../1.3.primes.2.3.block", "01.3.primes.2.3.block", "-0.3.omitted.2.3.block",
                    "1.9.coefficients.1.3.block", "1.3.primes.1.3.block", "1.3.primes.4.3.block",
                    "1.3.primes.2.68719476737.block", "1.3.primes.2.3.block\n"):
            with self.assertRaises(ValueError):
                writer.publish(bad,header,body)
        for name in ("0.3.coefficients.1.9.block","42.8.omitted.9.10.block"):
            writer.publish(name,header,body)
        path = next(self.root.glob("*.pack"))
        path.chmod(0o644)
        with self.assertRaisesRegex(ValueError,"private"):
            self.open()
        path.chmod(0o600)
        alt = self.root/("a"*64+".pack")
        os.link(path,alt)
        with self.assertRaisesRegex(ValueError,"private"):
            self.open()
        alt.unlink()
        alt.symlink_to(path)
        with self.assertRaises(OSError):
            self.open()
        alt.unlink()
        private(self.root/example(0)[0],b"mixed mode")
        with self.assertRaisesRegex(ValueError,"unexpected checkpoint file"):
            self.open()

    def test_stale_index_and_member_damage(self):
        writer = self.open(True)
        name,header,body = example(2)
        writer.publish(name,header,body)
        view = self.open()
        path, = self.root.glob("*.pack")
        old = path.stat().st_mtime_ns
        with path.open("r+b") as f:
            f.seek(-1,2)
            f.write(b"X")
        os.utime(path,ns=(old,old+10**9))
        with self.assertRaisesRegex(ValueError,"pack changed"):
            view.read(name)
        # A fresh scan validates only the directory. Both existing readers
        # compare this digest before accepting any payload.
        raw = self.open().read(name)
        self.assertNotEqual(raw[:32],sha256(raw[32:]).digest())
        previous = self.root.stat().st_mtime_ns
        private(self.root/("f"*64+".pack"),b"")
        os.utime(self.root,ns=(previous,previous+10**9))  # also on coarse filesystem clocks
        with self.assertRaisesRegex(ValueError,"directory changed"):
            len(view)
        with self.assertRaisesRegex(ValueError,"directory changed"):
            writer.publish(*example(3))

    def test_corrupt_directory_and_rehashed_invalid_offsets(self):
        name,header,body = example(0)
        key = name.encode("ascii")
        raw = header+body
        size = len(raw)
        def entry(offset=0,length=size,member=key):
            return groups._ENTRY.pack(len(member),offset,length)+member
        def pack(*items,payload=raw):
            directory = b"".join(items)
            start = groups._HEADER.pack(groups._MAGIC,len(items),len(directory))+directory
            path = self.root/(sha256(start).hexdigest()+".pack")
            private(path,start+payload)
            return path
        for fields,payload in (([entry(1)],raw),([entry(length=size-1)],raw),
                               ([entry(length=size+1)],raw),([entry(member=b"../bad")],raw),
                               ([entry(),entry(size)],raw*2),([entry(),entry(1)],raw*2),
                               ([entry()],raw[:-1]),([entry()],raw+b"X")):
            path = pack(*fields,payload=payload)
            with self.assertRaises(ValueError):
                self.open()
            path.unlink()
        path = pack(entry())
        path.rename(self.root/("0"*64+".pack"))
        with self.assertRaisesRegex(ValueError,"corrupt checkpoint directory"):
            self.open()


if __name__=="__main__":
    unittest.main()
