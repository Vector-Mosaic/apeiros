//! Fair ordering for callers of the same search adapter.
use crate::{Error, Result};
use std::os::fd::AsRawFd;
use std::os::unix::net::UnixStream;
use std::sync::{Arc, Condvar, Mutex, Weak};

fn unavailable() -> Error {
    Error::new(
        "embedding_unavailable",
        "The configured numerical adapter is unavailable; no substitute was selected",
    )
}

// A Core preview may return with a continuation and drop its connection.
// The ordered result is still useful. Let readers who are actually waiting
// go first, while retaining byte credit for previously passed work. Joiners
// on the same in-flight result restore its foreground priority immediately.
#[derive(Clone, Default)]
pub(crate) struct ReaderDemand(Arc<Mutex<Audience>>);

#[derive(Default)]
struct Audience {
    direct: bool,
    peers: Vec<Weak<UnixStream>>,
}

impl ReaderDemand {
    pub(crate) fn attach(&self, peer: Option<&Arc<UnixStream>>) {
        let mut audience = self.0.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(peer) = peer {
            audience.peers.push(Arc::downgrade(peer));
        } else {
            audience.direct = true;
        }
    }

    fn connected(&self) -> bool {
        let audience = self.0.lock().unwrap_or_else(|e| e.into_inner());
        audience.direct
            || audience.peers.iter().filter_map(Weak::upgrade).any(|peer| {
                // Never consume a subsequent frame. A caller may shut down only
                // its write side and still be waiting to read a reply. An
                // inconclusive probe therefore retains foreground priority.
                let mut fd = libc::pollfd {
                    fd: peer.as_raw_fd(),
                    events: 0,
                    revents: 0,
                };
                // SAFETY: the one descriptor lives through this synchronous
                // non-blocking call and the Arc keeps its socket open.
                let observed = unsafe { libc::poll(&mut fd, 1, 0) };
                observed <= 0 || fd.revents & (libc::POLLHUP | libc::POLLERR) == 0
            })
    }
}

struct Waiting {
    demand: Option<ReaderDemand>,
    arrival: u64,
    remaining: usize,
}

#[derive(Default)]
struct State {
    issued: u64,
    pending: Vec<Waiting>,
}

impl State {
    fn register(&mut self, work: usize) -> u64 {
        let key = self.issued;
        self.issued += 1;
        self.pending.push(Waiting {
            demand: None,
            arrival: key,
            remaining: work,
        });
        key
    }

    fn started(&mut self, key: u64, work: usize) {
        // Charge service once even if execution subsequently fails. Removing
        // the winner here preserves the arrival order of the other calls.
        for older in self.pending.iter_mut().take_while(|w| w.arrival != key) {
            older.remaining = older.remaining.saturating_sub(work);
            // A guest can have many abandoned previews from one burst. Apply
            // this turn's credit to its oldest overtaken reader once. Giving
            // every disconnected waiter the same credit lets the next one or
            // two live requests promote an entire queue ahead of the others.
            // The physical transport (no reader demand) keeps its existing
            // independent ordering across connected guest pipes.
            if older.demand.is_some() {
                break;
            }
        }
        self.pending.retain(|w| w.arrival != key);
    }

    fn next_reader(&self) -> Option<u64> {
        // No syscalls on the idle or uncontended path. Once fully credited
        // a reader wins even against a stream of new foreground requests.
        if self.pending.len() <= 1 {
            return self.pending.first().map(|w| w.arrival);
        }
        self.pending
            .iter()
            .min_by_key(|w| {
                let detached =
                    w.remaining != 0 && w.demand.as_ref().is_some_and(|d| !d.connected());
                (detached, w.remaining)
            })
            .map(|w| w.arrival)
    }

}

/// Share a single ranking adapter between searches. New previews can
/// enter the queue while an existing request is being processed.
#[derive(Default)]
pub(crate) struct ReaderTurns {
    state: Mutex<(State, Option<u64>)>,
    changed: Condvar,
}

pub(crate) struct ReaderTurn<'a>(&'a ReaderTurns);

impl ReaderTurns {
    #[cfg(test)]
    fn enter(&self, bytes: usize) -> Result<ReaderTurn<'_>> {
        let demand = ReaderDemand::default();
        demand.attach(None);
        self.enter_for(bytes, &demand)
    }

    pub(crate) fn enter_for(&self, bytes: usize, demand: &ReaderDemand) -> Result<ReaderTurn<'_>> {
        let work = bytes.max(1);
        let mut state = self.state.lock().map_err(|_| unavailable())?;
        let key = state.0.register(work);
        state.0.pending.last_mut().unwrap().demand = Some(demand.clone());
        if state.1.is_none() {
            state.1 = Some(key);
        }
        while state.1 != Some(key) {
            state = self.changed.wait(state).map_err(|_| unavailable())?;
        }
        state.0.started(key, work);
        Ok(ReaderTurn(self))
    }
}

impl Drop for ReaderTurn<'_> {
    fn drop(&mut self) {
        let mut state = self.0.state.lock().unwrap_or_else(|e| e.into_inner());
        // Pick once while releasing. Changes in socket readiness between
        // two awakened callers cannot leave both waiting on one another.
        state.1 = state.0.next_reader();
        self.0.changed.notify_all();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{Duration, Instant};

    #[test]
    fn a_waiting_reader_overtakes_a_detached_preview_without_losing_its_result() {
        let q = ReaderTurns::default();
        let running = q.enter(10).unwrap();
        let (tx, rx) = std::sync::mpsc::channel();
        let (read, client) = UnixStream::pair().unwrap();
        let read = Arc::new(read);
        let preview = ReaderDemand::default();
        preview.attach(Some(&read));
        client.shutdown(std::net::Shutdown::Write).unwrap();
        assert!(preview.connected(), "a half-closed client can still read");
        std::thread::scope(|scope| {
            let reader = &q;
            let wait = |n| {
                let until = Instant::now() + Duration::from_secs(5);
                while reader.state.lock().unwrap().0.pending.len() != n {
                    assert!(Instant::now() < until);
                    std::thread::yield_now();
                }
            };
            let first = tx.clone();
            scope.spawn(move || {
                let _turn = reader.enter_for(5, &preview).unwrap();
                first.send("preview").unwrap();
            });
            wait(1);
            drop(client);
            scope.spawn(move || {
                let _turn = reader.enter(500).unwrap();
                tx.send("connected").unwrap();
            });
            wait(2);
            drop(running);
            assert_eq!(
                rx.recv_timeout(Duration::from_secs(5)).unwrap(),
                "connected"
            );
            assert_eq!(rx.recv_timeout(Duration::from_secs(5)).unwrap(), "preview");
        });
        assert_eq!(Arc::strong_count(&read), 1);
    }

    #[test]
    fn a_joiner_promotes_a_shared_ranking_and_aging_outlives_disconnects() {
        let mut q = State::default();
        let d = ReaderDemand::default();
        let (socket, other) = UnixStream::pair().unwrap();
        let socket = Arc::new(socket);
        d.attach(Some(&socket));
        let preview = q.register(20);
        q.pending.last_mut().unwrap().demand = Some(d.clone());
        let near = q.register(25);
        let later = q.register(35);
        drop(other);
        assert_eq!(q.next_reader(), Some(near));
        let (second, peer) = UnixStream::pair().unwrap();
        let second = Arc::new(second);
        d.attach(Some(&second));
        assert_eq!(q.next_reader(), Some(preview));
        drop(peer);
        assert_eq!(q.next_reader(), Some(near));
        q.started(near, 25);
        assert_eq!(q.next_reader(), Some(preview));
        q.started(preview, 20);
        assert_eq!(q.next_reader(), Some(later));
    }

    #[test]
    fn a_burst_of_detached_pages_cannot_multiply_credit_or_starve() {
        let mut q = State::default();
        let old = (0..28)
            .map(|_| {
                let key = q.register(24);
                q.pending.last_mut().unwrap().demand = Some(ReaderDemand::default());
                key
            })
            .collect::<Vec<_>>();
        let mut connected = Vec::new();
        for _ in 0..28 {
            let key = q.register(30);
            let live = ReaderDemand::default();
            live.attach(None);
            q.pending.last_mut().unwrap().demand = Some(live);
            connected.push(key);
        }
        for (waiting, older) in connected.into_iter().zip(old) {
            assert_eq!(q.next_reader(), Some(waiting));
            q.started(waiting, 30);
            assert_eq!(q.next_reader(), Some(older));
            q.started(older, 24);
        }
        assert!(q.pending.is_empty());
    }

    #[test]
    fn previews_run_between_deep_turns_and_failures_release_the_pipe() {
        let q = ReaderTurns::default();
        let running = q.enter(10000).unwrap();
        let (tx, rx) = std::sync::mpsc::channel();
        std::thread::scope(|scope| {
            let reader = &q;
            let wait = |expected: usize| {
                let deadline = Instant::now() + Duration::from_secs(5);
                while reader.state.lock().unwrap().0.pending.len() != expected {
                    assert!(Instant::now() < deadline);
                    std::thread::yield_now();
                }
            };
            let deep = tx.clone();
            scope.spawn(move || {
                let _turn = reader.enter(10000).unwrap();
                deep.send("deep").unwrap();
            });
            wait(1);
            scope.spawn(move || {
                let _turn = reader.enter(12).unwrap();
                tx.send("preview").unwrap();
                // No success/acknowledgement needed to release this turn.
            });
            wait(2);
            drop(running);
            assert_eq!(rx.recv_timeout(Duration::from_secs(5)).unwrap(), "preview");
            assert_eq!(rx.recv_timeout(Duration::from_secs(5)).unwrap(), "deep");
        });
        assert!(q.state.lock().unwrap().1.is_none());
    }
}
