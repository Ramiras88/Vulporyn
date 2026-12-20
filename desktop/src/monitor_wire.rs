//! VP1: one requested line per sample, no terminal or shell output.
use std::time::{Duration, Instant};

pub const MAX_LINE: usize = 256;
pub type Frame = [f64; 9];

struct Sample([Option<u64>; 10]);

impl Sample {
    pub fn parse(line: &[u8]) -> Option<Self> {
        if line.len() > MAX_LINE {
            return None;
        }
        let body = std::str::from_utf8(line)
            .ok()?
            .strip_prefix("VP1 ")?
            .strip_suffix('\n')?;
        let mut fields = body.split(' ');
        let mut values = [None; 10];
        for value in &mut values {
            let token = fields.next()?;
            if token != "-" {
                if token.len() > 20 || !token.bytes().all(|b| b.is_ascii_digit()) {
                    return None;
                }
                *value = Some(token.parse().ok()?);
            }
        }
        fields.next().is_none().then_some(Self(values))
    }

    pub fn frame(&self, prev: Option<&Self>) -> Frame {
        let [cs, total, idle, cores, mem, available, disk, used, rx, tx] = self.0;
        let [old_cs, old_total, old_idle, old_cores, _, _, _, _, old_rx, old_tx] =
            prev.map_or([None; 10], |p| p.0);
        let delta = |v: Option<u64>, old: Option<u64>| v?.checked_sub(old?);
        // Never bridge a reset or a gap longer than the graph history.
        let elapsed = delta(cs, old_cs).filter(|n| (1..=6000).contains(n));
        let cpu = match (elapsed, delta(total, old_total), delta(idle, old_idle)) {
            (Some(_), Some(t), Some(i))
                if t > 0
                    && i <= t
                    && idle <= total
                    && old_idle <= old_total
                    && cores == old_cores =>
            {
                100. * (t - i) as f64 / t as f64
            }
            _ => -1.,
        };
        let rate = |bytes| match (elapsed, bytes) {
            (Some(dt), Some(n)) => 100. * n as f64 / dt as f64,
            _ => -1.,
        };
        let gauge = |v: Option<u64>| v.map_or(-1., |n| n as f64);
        let positive = |v: Option<u64>| v.filter(|n| *n > 0);
        let mem = positive(mem);
        let disk = positive(disk);
        [
            cpu,
            gauge(positive(cores)),
            gauge(mem),
            gauge(available.filter(|n| mem.is_none_or(|m| *n <= m))),
            gauge(disk),
            gauge(used.filter(|n| disk.is_none_or(|d| *n <= d))),
            rate(delta(rx, old_rx)),
            rate(delta(tx, old_tx)),
            cs.map_or(-1., |n| n as f64 / 100.),
        ]
    }
}

// One outstanding request and a single replaceable UI frame. No I/O while
// this state is locked: tick returns true to commit one stdin request.
#[derive(Default)]
pub struct Collector {
    deadline: Option<Instant>,
    last: Option<Instant>,
    previous: Option<Sample>,
    frame: Option<Frame>,
    line: Vec<u8>,
    seconds: i32,
    paused: bool,
    discard: bool,
}

impl Collector {
    pub fn configure(&mut self, seconds: i32, paused: bool) {
        self.seconds = seconds;
        self.paused = paused;
        if paused {
            // Drain the single in-flight reply, even after a rapid resume.
            self.discard = self.deadline.is_some();
            self.previous = None;
            self.last = None;
            self.frame = None;
        }
    }

    pub fn tick(&mut self, now: Instant, input: &[u8]) -> Result<bool, ()> {
        let Some(deadline) = self.deadline else {
            if !input.is_empty() {
                return Err(());
            }
            let seconds = match self.seconds {
                2 | 10 => self.seconds as u64,
                _ => 5,
            };
            if !self.paused
                && self
                    .last
                    .is_none_or(|t| now.duration_since(t) >= Duration::from_secs(seconds))
            {
                let timeout = if self.last.is_none() { 30 } else { 12 };
                self.deadline = Some(now + Duration::from_secs(timeout));
                return Ok(true);
            }
            return Ok(false);
        };
        if now >= deadline || input.len() > MAX_LINE - self.line.len() {
            return Err(());
        }
        self.line.extend_from_slice(input);
        if input.contains(&b'\n') {
            let sample = Sample::parse(&self.line).ok_or(())?;
            if !self.discard {
                self.frame = Some(sample.frame(self.previous.as_ref()));
                self.previous = Some(sample);
                self.last = Some(now);
            }
            self.discard = false;
            self.deadline = None;
            self.line.clear();
        } else if self.line.len() == MAX_LINE {
            return Err(());
        }
        Ok(false)
    }

    pub fn take(&mut self) -> Option<Frame> {
        self.frame.take()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn invalid_gauges_hotplug_and_stale_baselines() {
        let first = Sample::parse(b"VP1 100 200 50 4 800 300 5000 400 10 20\n").unwrap();
        let next = |line: &[u8]| Sample::parse(line).unwrap().frame(Some(&first));
        let f = next(b"VP1 200 300 75 8 800 801 5000 5001 20 30\n");
        assert_eq!([f[0], f[3], f[5], f[6], f[7]], [-1., -1., -1., 10., 10.]);
        let f = next(b"VP1 6101 300 75 4 0 0 0 0 20 30\n");
        assert_eq!([f[0], f[2], f[4], f[6], f[7]], [-1.; 5]);
        let invalid = Sample::parse(b"VP1 100 200 220 0 - - - - 10 20\n").unwrap();
        assert_eq!(invalid.frame(None)[1], -1.);
        let later = Sample::parse(b"VP1 200 300 240 0 - - - - 10 20\n").unwrap();
        assert_eq!(later.frame(Some(&invalid))[0], -1.);
        assert!(Sample::parse(b"VP1 000000000000000000000 1 1 4 - - - - - -\n").is_none());
    }

    #[test]
    fn switching_interval_retimes_the_next_request() {
        let start = Instant::now();
        for (setting, interval) in [(2, 2), (10, 10), (0, 5), (5, 5), (-1, 5), (3, 5)] {
            let mut probe = Collector::default();
            probe.tick(start, b"").unwrap();
            probe.tick(start, LINE).unwrap();
            probe.configure(setting, false);
            let at = start + Duration::from_secs(interval);
            assert_eq!(probe.tick(at - Duration::from_millis(1), b""), Ok(false));
            assert_eq!(probe.tick(at, b""), Ok(true));
        }
    }

    #[test]
    fn pause_discards_pending_output_and_resets_baseline_on_resume() {
        let mut c = Collector::default();
        let t = Instant::now();
        c.tick(t, b"").unwrap();
        c.tick(t, LINE).unwrap();
        let t = t + Duration::from_secs(5);
        assert_eq!(c.tick(t, b""), Ok(true));
        c.configure(2, true);
        assert!(c.take().is_none());
        assert_eq!(c.tick(t, LINE), Ok(false));
        assert!(c.take().is_none());
        let t = t + Duration::from_secs(100);
        assert_eq!(c.tick(t, b""), Ok(false));
        c.configure(2, false);
        assert_eq!(c.tick(t, b""), Ok(true));
        c.tick(t, b"VP1 500 200 60 4 - - - - 130 140\n").unwrap();
        let f = c.take().unwrap();
        assert_eq!([f[0], f[6], f[7]], [-1.; 3]);
    }

    #[test]
    fn refuse_unsolicited_extra_or_oversized_output() {
        let t = Instant::now();
        assert_eq!(Collector::default().tick(t, LINE), Err(()));
        for bad in [LINE.repeat(2), [LINE, b"x"].concat(), vec![b'0'; MAX_LINE]] {
            let mut c = Collector::default();
            c.tick(t, b"").unwrap();
            assert_eq!(c.tick(t, &bad), Err(()));
            assert!(c.take().is_none());
        }
    }

    #[test]
    fn timeout_is_absolute_even_on_slow_partial_output() {
        let t = Instant::now();
        let mut c = Collector::default();
        c.tick(t, b"").unwrap();
        assert_eq!(c.tick(t + Duration::from_secs(5), b"VP"), Ok(false));
        assert_eq!(c.tick(t + Duration::from_secs(60), b"1"), Err(()));
    }

    const LINE: &[u8] = b"VP1 150 100 50 4 - - - - 30 40\n";

    #[test]
    fn no_overlapping_requests_and_take_only_once() {
        let t = Instant::now();
        let mut c = Collector::default();
        assert_eq!(c.tick(t, b""), Ok(true));
        assert_eq!(c.tick(t, &LINE[..5]), Ok(false));
        assert!(c.take().is_none());
        assert_eq!(c.tick(t, &LINE[5..]), Ok(false));
        assert_eq!(c.take(), Some(Sample::parse(LINE).unwrap().frame(None)));
        assert!(c.take().is_none());
        assert_eq!(c.tick(t + Duration::from_secs(4), b""), Ok(false));
        assert_eq!(c.tick(t + Duration::from_secs(5), b""), Ok(true));
        assert_eq!(c.tick(t + Duration::from_secs(11), b""), Ok(false));
    }

    #[test]
    fn unavailable_and_rolled_back_counters_are_not_zero() {
        let empty = Sample::parse(b"VP1 - - - - - - - - - -\n").unwrap();
        let first = Sample::parse(b"VP1 100 900 400 2 20 0 - - 80 90\n").unwrap();
        assert_eq!(empty.frame(Some(&first)), [-1.; 9]);
        assert_eq!(first.frame(Some(&empty)), first.frame(None));
        let rates = |line: &[u8]| {
            let f = Sample::parse(line).unwrap().frame(Some(&first));
            [f[0], f[6], f[7]]
        };
        assert_eq!(rates(b"VP1 200 901 402 - - - - - 5 100\n"), [-1., -1., 10.]);
        assert_eq!(rates(b"VP1 200 900 400 - - - - - 88 -\n"), [-1., 8., -1.]);
        assert_eq!(rates(b"VP1 200 899 399 - - - - - - 0\n"), [-1.; 3]);
        assert_eq!(rates(b"VP1 100 950 430 - - - - - 88 95\n"), [-1.; 3]);
        assert_eq!(rates(b"VP1 99 950 430 - - - - - 88 95\n"), [-1.; 3]);
    }

    #[test]
    fn exactly_one_bounded_unsigned_vp1_line() {
        let good = "VP1 12 15 1 4 5 2 7 6 9 10\n";
        for bad in [
            good.replace("VP1", "VP2"),
            good.replace("12", "+12"),
            good.replace("12", "-12"),
            good.replace("12", "18446744073709551616"),
            good.replace("12", &"0".repeat(1024)),
            good.replace("12", "12.0"),
            good.replace("12 ", ""),
            good.replace("12 ", "12  "),
            good.replace("12 ", "12\t"),
            good.replace("12 ", "12 3 "),
            good.replace('\n', "\r\n"),
            good.trim().to_owned(),
            format!("banner\n{good}"),
            good.repeat(2),
        ] {
            assert!(Sample::parse(bad.as_bytes()).is_none(), "{bad:?}");
        }
        assert!(Sample::parse(b"VP1 12 15 1 4 5 2 7 6 9 \xff\n").is_none());
    }

    #[test]
    fn deltas_use_remote_clock_and_integer_differences() {
        let first = Sample::parse(b"VP1 150 100 50 4 - - - - 18446744073709551365 40\n").unwrap();
        let now = Sample::parse(b"VP1 400 500 150 4 - - - - 18446744073709551615 40\n").unwrap();
        assert_eq!(
            now.frame(Some(&first)),
            [75., 4., -1., -1., -1., -1., 100., 0., 4.]
        );
    }

    #[test]
    fn first_sample_only_has_gauges() {
        let first = Sample::parse(b"VP1 12345 200 60 8 4000 3200 12000 4200 300 800\n").unwrap();
        assert_eq!(
            first.frame(None),
            [-1., 8., 4000., 3200., 12000., 4200., -1., -1., 123.45]
        );
    }
}
