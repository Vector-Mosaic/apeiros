//! Fair ordering for callers of the same search adapter.
use crate::{Error, Result};
use std::os::fd::AsRawFd;
use std::os::unix::net::UnixStream;
use std::sync::{Arc, Condvar, Mutex, Weak};
use std::time::Duration;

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

// A bounded first page can explicitly leave its initial inference unstarted.
// A second consumer, a continuation or any admitted numerical turn commits
// the ordering to normal completion, even when all readers later disconnect.
#[derive(Clone, Copy, Default, PartialEq, Eq)]
enum FirstFrame {
    #[default]
    Required,
    Optional,
    Withdrawn,
}

#[derive(Default)]
struct Audience {
    direct: bool,
    peers: Vec<Weak<UnixStream>>,
    first: FirstFrame,
}

fn peer_events(peer: &UnixStream) -> i16 {
    // Never consume a subsequent request. A writer half-close preserves
    // the read side. An inconclusive probe always retains the work.
    let mut fd = libc::pollfd {
        fd: peer.as_raw_fd(),
        events: 0,
        revents: 0,
    };
    // SAFETY: the descriptor lives through this non-blocking call.
    if unsafe { libc::poll(&mut fd, 1, 0) } > 0 {
        fd.revents
    } else {
        0
    }
}

impl ReaderDemand {
    pub(crate) fn initial(peer: Option<&Arc<UnixStream>>, defer_unstarted: bool) -> Self {
        Self(Arc::new(Mutex::new(Audience {
            direct: peer.is_none(),
            peers: peer.into_iter().map(Arc::downgrade).collect(),
            first: if defer_unstarted && peer.is_some() {
                FirstFrame::Optional
            } else {
                FirstFrame::Required
            },
        })))
    }

    // Joining and withdrawal linearize on this mutex. A late caller must
    // claim a fresh cache slot rather than inherit an absent peer's error.
    pub(crate) fn attach(&self, peer: Option<&Arc<UnixStream>>) -> bool {
        let mut audience = self.0.lock().unwrap_or_else(|e| e.into_inner());
        if audience.first == FirstFrame::Withdrawn {
            return false;
        }
        audience.first = FirstFrame::Required;
        if let Some(peer) = peer {
            audience.peers.push(Arc::downgrade(peer));
        } else {
            audience.direct = true;
        }
        true
    }

    fn queued(&self) -> FirstFrame {
        let mut audience = self.0.lock().unwrap_or_else(|e| e.into_inner());
        if audience.first == FirstFrame::Optional
            && let [only] = audience.peers.as_slice()
            && let Some(peer) = only.upgrade()
            && peer_events(&peer) & libc::POLLHUP != 0
        {
            audience.first = FirstFrame::Withdrawn;
        }
        audience.first
    }

    fn connected(&self) -> bool {
        let audience = self.0.lock().unwrap_or_else(|e| e.into_inner());
        audience.direct
            || audience
                .peers
                .iter()
                .filter_map(Weak::upgrade)
                .any(|peer| peer_events(&peer) & (libc::POLLHUP | libc::POLLERR) == 0)
    }
}

struct Waiting {
    demand: Option<ReaderDemand>,
    arrival: u64,
    remaining: usize,
    // Guest only. Ordering uses work to a useful complete result. A turn
    // still executes and credits only the frame that is actually ready.
    rank_bytes: usize,
    pass_budget: usize,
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
            rank_bytes: work,
            pass_budget: usize::MAX,
        });
        key
    }

    fn register_reader(&mut self, frame: usize, rank_bytes: usize, demand: &ReaderDemand) -> u64 {
        let key = self.register(frame);
        let reader = self.pending.last_mut().unwrap();
        reader.demand = Some(demand.clone());
        reader.rank_bytes = rank_bytes.max(frame);
        key
    }

    fn started(&mut self, key: u64, work: usize) {
        // Charge service once even if execution subsequently fails. Removing
        // the winner here preserves the arrival order of the other calls.
        let at = self.pending.iter().position(|w| w.arrival == key).unwrap();
        let winner = self.pending.remove(at);
        for older in &mut self.pending[..at] {
            if older.demand.is_some() {
                // Credit only the oldest passed reader. Let one comparable
                // ranking finish rather than promoting a detached frame after
                // every slice. An older frame earns its turn after at most
                // the first passing rank's work or its own frame, whichever
                // is larger. Even an endless stream of new joins can only
                // shorten that budget. A single-frame turn keeps byte aging.
                let cost = winner.rank_bytes.max(older.remaining);
                older.pass_budget = older.pass_budget.min(cost).saturating_sub(work);
                break;
            }
            // The physical transport still credits every older pipe.
            older.remaining = older.remaining.saturating_sub(work);
        }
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
                if w.pass_budget == 0 {
                    return (false, 0);
                }
                (
                    w.demand.as_ref().is_some_and(|d| !d.connected()),
                    w.rank_bytes,
                )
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

pub(crate) struct ReaderTurn<'a> {
    queue: &'a ReaderTurns,
    active: bool,
}

impl ReaderTurns {
    #[cfg(test)]
    fn enter(&self, bytes: usize) -> Result<ReaderTurn<'_>> {
        let demand = ReaderDemand::default();
        demand.attach(None);
        self.enter_for(bytes, &demand)
    }

    pub(crate) fn enter_for(&self, bytes: usize, demand: &ReaderDemand) -> Result<ReaderTurn<'_>> {
        let mut turn = self.sequence();
        turn.enter(bytes, bytes, demand)?;
        // Ranking slices reuse the same demand after this initial admission.
        demand.0.lock().unwrap_or_else(|e| e.into_inner()).first = FirstFrame::Required;
        Ok(turn)
    }

    pub(crate) fn sequence(&self) -> ReaderTurn<'_> {
        ReaderTurn {
            queue: self,
            active: false,
        }
    }
}

impl ReaderTurn<'_> {
    /// Register the next ready slice *before* yielding the previous one.
    /// Otherwise a lone live ranking necessarily gives a detached reader
    /// the pipe between every two frames, even when it has priority.
    pub(crate) fn enter(
        &mut self,
        bytes: usize,
        rank_bytes: usize,
        demand: &ReaderDemand,
    ) -> Result<()> {
        let work = bytes.max(1);
        let mut state = self.queue.state.lock().map_err(|_| unavailable())?;
        let key = state.0.register_reader(work, rank_bytes, demand);
        if self.active {
            self.active = false;
            state.1 = state.0.next_reader();
            if state.1 != Some(key) {
                self.queue.changed.notify_all();
            }
        } else if state.1.is_none() {
            state.1 = Some(key);
        }
        while state.1 != Some(key) {
            state = match demand.queued() {
                FirstFrame::Required => {
                    self.queue.changed.wait(state).map_err(|_| unavailable())?
                }
                // Peer closure need not coincide with an adapter wakeup.
                FirstFrame::Optional => {
                    self.queue
                        .changed
                        .wait_timeout(state, Duration::from_millis(500))
                        .map_err(|_| unavailable())?
                        .0
                }
                FirstFrame::Withdrawn => {
                    // The key has never owned the pipe. Preserve the chosen
                    // turn and every remaining reader's order and credit.
                    state.0.pending.retain(|w| w.arrival != key);
                    return Err(crate::Error::new(
                        "disconnected_before_inference",
                        "The initial page disconnected before numerical admission",
                    ));
                }
            };
        }
        state.0.started(key, work);
        self.active = true;
        Ok(())
    }
}

impl Drop for ReaderTurn<'_> {
    fn drop(&mut self) {
        if !self.active {
            return;
        }
        let mut state = self.queue.state.lock().unwrap_or_else(|e| e.into_inner());
        // Pick once while releasing. Changes in socket readiness between
        // two awakened callers cannot leave both waiting on one another.
        state.1 = state.0.next_reader();
        self.queue.changed.notify_all();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Instant;

    #[test]
    fn optional_page_releases_its_wait_before_the_busy_pipe_returns() {
        let q = Arc::new(ReaderTurns::default());
        let held = q.enter(50).unwrap();
        let (socket, client) = UnixStream::pair().unwrap();
        let socket = Arc::new(socket);
        let demand = ReaderDemand::initial(Some(&socket), true);
        client.shutdown(std::net::Shutdown::Write).unwrap();
        assert!(demand.queued() == FirstFrame::Optional);
        let queue = q.clone();
        let (tx, rx) = std::sync::mpsc::channel();
        let waiter = std::thread::spawn(move || {
            let code = queue.enter_for(10, &demand).err().map(|e| e.code);
            tx.send(code).unwrap();
        });
        let until = Instant::now() + Duration::from_secs(5);
        while q.state.lock().unwrap().0.pending.len() != 1 {
            assert!(Instant::now() < until);
            std::thread::yield_now();
        }
        drop(client);
        let observed = rx.recv_timeout(Duration::from_secs(5));
        assert!(q.state.lock().unwrap().0.pending.is_empty());
        drop(held);
        waiter.join().unwrap();
        assert_eq!(
            observed.unwrap().as_deref(),
            Some("disconnected_before_inference")
        );
    }

    #[test]
    fn joined_and_admitted_pages_outlive_the_last_peer() {
        let q = ReaderTurns::default();
        let (socket, client) = UnixStream::pair().unwrap();
        let socket = Arc::new(socket);
        let admitted = ReaderDemand::initial(Some(&socket), true);
        drop(q.enter_for(10, &admitted).unwrap());
        let joined = ReaderDemand::initial(Some(&socket), true);
        let (other, peer) = UnixStream::pair().unwrap();
        let other = Arc::new(other);
        assert!(joined.attach(Some(&other)));
        drop(client);
        drop(peer);
        assert!(admitted.queued() == FirstFrame::Required);
        assert!(joined.queued() == FirstFrame::Required);
        assert!(ReaderDemand::initial(Some(&socket), false).queued() == FirstFrame::Required);
        assert!(ReaderDemand::initial(None, true).queued() == FirstFrame::Required);
    }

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
    fn foreground_orders_complete_between_aged_detached_frames() {
        let mut q = State::default();
        let live = ReaderDemand::default();
        live.attach(None);
        let detached = (0..58)
            .map(|_| q.register_reader(24, 24, &ReaderDemand::default()))
            .collect::<Vec<_>>();
        // Identical next frame costs, longest rank arrives first.
        let ranks = (2..=11)
            .rev()
            .map(|frames| (frames, q.register_reader(30, 30 * frames, &live)))
            .collect::<Vec<_>>();
        for ((frames, mut key), &old) in ranks.into_iter().rev().zip(&detached) {
            for left in (1..=frames).rev() {
                assert_eq!(q.next_reader(), Some(key));
                q.started(key, 30);
                if left > 1 {
                    key = q.register_reader(30, 30 * (left - 1), &live);
                }
            }
            assert_eq!(q.next_reader(), Some(old));
            q.started(old, 24);
        }
        for &old in &detached[10..] {
            assert_eq!(q.next_reader(), Some(old));
            q.started(old, 24);
        }
        assert!(q.pending.is_empty());
    }

    #[test]
    fn joins_and_larger_ranks_cannot_extend_the_oldest_frames_wait() {
        let mut q = State::default();
        let live = ReaderDemand::default();
        live.attach(None);
        let deferred = ReaderDemand::default();
        let oldest = q.register_reader(15, 100, &deferred);
        let first = q.register_reader(10, 30, &live);
        assert_eq!(q.next_reader(), Some(first));
        q.started(first, 10);

        let second = q.register_reader(10, 200, &live);
        let (read, client) = UnixStream::pair().unwrap();
        let read = Arc::new(read);
        deferred.attach(Some(&read));
        client.shutdown(std::net::Shutdown::Write).unwrap();
        assert_eq!(
            q.next_reader(),
            Some(oldest),
            "a new reader can still receive"
        );
        drop(client);
        assert_eq!(q.next_reader(), Some(second));
        q.started(second, 10);
        let third = q.register_reader(10, 300, &live);
        assert_eq!(q.next_reader(), Some(third));
        q.started(third, 10);
        q.register_reader(1, 1, &live);
        assert_eq!(
            q.next_reader(),
            Some(oldest),
            "original credit was retained"
        );
    }

    #[test]
    fn a_single_foreground_reader_can_requeue_before_yielding_the_pipe() {
        let queue = ReaderTurns::default();
        let (tx, rx) = std::sync::mpsc::channel();
        std::thread::scope(|scope| {
            let live = ReaderDemand::default();
            live.attach(None);
            let mut turn = queue.sequence();
            turn.enter(30, 90, &live).unwrap();
            let reader = &queue;
            scope.spawn(move || {
                let _turn = reader.enter_for(24, &ReaderDemand::default()).unwrap();
                tx.send(()).unwrap();
            });
            let deadline = Instant::now() + Duration::from_secs(5);
            while queue.state.lock().unwrap().0.pending.is_empty() {
                assert!(Instant::now() < deadline);
                std::thread::yield_now();
            }
            turn.enter(30, 60, &live).unwrap();
            turn.enter(30, 30, &live).unwrap();
            assert!(rx.try_recv().is_err());
            drop(turn);
            rx.recv_timeout(Duration::from_secs(5)).unwrap();
        });
        assert!(queue.state.lock().unwrap().1.is_none());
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
