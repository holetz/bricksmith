//! The wait between restarts of the `bricksmith portal serve` child: 1 s, doubling up to 60 s, reset once
//! a start reaches `ready`.

use std::time::Duration;

const FIRST_WAIT: Duration = Duration::from_secs(1);
const MAX_WAIT: Duration = Duration::from_secs(60);

/// The wait before the next start, growing while starts keep failing.
#[derive(Debug)]
pub struct Backoff {
    first: Duration,
    next: Duration,
}

impl Default for Backoff {
    fn default() -> Self {
        Self::starting_at(FIRST_WAIT)
    }
}

impl Backoff {
    fn starting_at(first: Duration) -> Self {
        Self { first, next: first }
    }

    /// The wait to sleep now; the following one doubles, capped at a minute.
    pub fn failed(&mut self) -> Duration {
        let wait = self.next;
        self.next = (self.next * 2).min(MAX_WAIT);
        wait
    }

    /// A start reached `ready`: the next failure waits the first step again.
    pub fn succeeded(&mut self) {
        self.next = self.first;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wait_doubles_and_resets_on_success() {
        let mut backoff = Backoff::starting_at(Duration::from_millis(1));
        assert_eq!(backoff.failed(), Duration::from_millis(1));
        assert_eq!(backoff.failed(), Duration::from_millis(2));
        assert_eq!(backoff.failed(), Duration::from_millis(4));
        backoff.succeeded();
        assert_eq!(backoff.failed(), Duration::from_millis(1));
    }

    #[test]
    fn wait_caps_at_one_minute() {
        let mut backoff = Backoff::default();
        for _ in 0..10 {
            backoff.failed();
        }
        assert_eq!(backoff.failed(), MAX_WAIT);
    }
}
