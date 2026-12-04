//! Pure-Rust 5-field Cron parser and scheduler helper using `chrono`.
//!
//! Format: `minute hour day_of_month month day_of_week` (UTC)
//! Supports `*`, `*/step`, single integers, inclusive ranges `a-b`, stepped ranges `a-b/step`,
//! comma lists, and weekday `0` or `7` for Sunday.

use chrono::{DateTime, Datelike, Duration, Timelike, Utc};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CronSchedule {
    minutes: Vec<bool>,     // 0..=59 (len 60)
    hours: Vec<bool>,       // 0..=23 (len 24)
    days: Vec<bool>,        // 1..=31 (len 32)
    months: Vec<bool>,      // 1..=12 (len 13)
    weekdays: Vec<bool>,    // 0..=6 where 0=Sun (len 7)
    dom_wildcard: bool,
    dow_wildcard: bool,
}

impl CronSchedule {
    pub fn parse(expr: &str) -> Result<Self, String> {
        let fields: Vec<&str> = expr.split_whitespace().collect();
        if fields.len() != 5 {
            return Err(format!(
                "Cron expression must have 5 fields (`min hour dom mon dow`), got {}",
                fields.len()
            ));
        }

        let minutes = parse_field(fields[0], 0, 59, false)?;
        let hours = parse_field(fields[1], 0, 23, false)?;
        let days = parse_field(fields[2], 1, 31, false)?;
        let months = parse_field(fields[3], 1, 12, false)?;
        let weekdays = parse_field(fields[4], 0, 7, true)?;

        Ok(Self {
            minutes,
            hours,
            days,
            months,
            weekdays,
            dom_wildcard: fields[2] == "*",
            dow_wildcard: fields[4] == "*",
        })
    }

    pub fn matches(&self, dt: &DateTime<Utc>) -> bool {
        let min = dt.minute() as usize;
        let hour = dt.hour() as usize;
        let dom = dt.day() as usize;
        let month = dt.month() as usize;
        let dow = dt.weekday().num_days_from_sunday() as usize;

        if !self.minutes[min] || !self.hours[hour] || !self.months[month] {
            return false;
        }

        match (self.dom_wildcard, self.dow_wildcard) {
            (true, true) => true,
            (false, true) => self.days[dom],
            (true, false) => self.weekdays[dow],
            // Standard Vixie cron: if both dom & dow are restricted, match either.
            (false, false) => self.days[dom] || self.weekdays[dow],
        }
    }

    /// Computes the earliest strictly-future UTC timestamp matching this schedule
    /// within a bounded 366-day horizon (minute granularity).
    pub fn next_after(&self, from: DateTime<Utc>) -> Option<DateTime<Utc>> {
        let truncated = from
            .with_second(0)
            .and_then(|d| d.with_nanosecond(0))
            .unwrap_or(from);
        let mut cursor = truncated + Duration::minutes(1);
        let max_steps = 366 * 24 * 60;

        for _ in 0..max_steps {
            if self.matches(&cursor) {
                return Some(cursor);
            }
            if !self.months[cursor.month() as usize] {
                cursor += Duration::days(1);
                cursor = cursor
                    .with_hour(0)
                    .and_then(|d| d.with_minute(0))
                    .unwrap_or(cursor);
                continue;
            }
            if !self.hours[cursor.hour() as usize] {
                cursor += Duration::hours(1);
                cursor = cursor.with_minute(0).unwrap_or(cursor);
                continue;
            }
            cursor += Duration::minutes(1);
        }
        None
    }
}

pub fn validate_cron_expr(expr: &str) -> Result<(), String> {
    let sched = CronSchedule::parse(expr)?;
    if sched.next_after(Utc::now()).is_none() {
        return Err("Cron expression never triggers within the next 366 days".to_string());
    }
    Ok(())
}

fn parse_field(field: &str, min: usize, max: usize, wrap_sunday: bool) -> Result<Vec<bool>, String> {
    let len = if wrap_sunday { 7 } else { max + 1 };
    let mut allowed = vec![false; len];

    for part in field.split(',') {
        let part = part.trim();
        if part.is_empty() {
            return Err(format!("Empty cron field segment in `{field}`"));
        }

        let (range_part, step) = if let Some((lhs, rhs)) = part.split_once('/') {
            let step_val: usize = rhs
                .parse()
                .map_err(|_| format!("Invalid cron step `{rhs}`"))?;
            if step_val == 0 {
                return Err("Cron step must be greater than zero".to_string());
            }
            (lhs, step_val)
        } else {
            (part, 1usize)
        };

        let (start, end) = if range_part == "*" {
            (min, if wrap_sunday { 6 } else { max })
        } else if let Some((a, b)) = range_part.split_once('-') {
            let start_v: usize = a
                .parse()
                .map_err(|_| format!("Invalid cron range start `{a}`"))?;
            let end_v: usize = b
                .parse()
                .map_err(|_| format!("Invalid cron range end `{b}`"))?;
            if start_v < min || end_v > max || start_v > end_v {
                return Err(format!(
                    "Cron range `{range_part}` outside bounds [{min}, {max}]"
                ));
            }
            (start_v, end_v)
        } else {
            let val: usize = range_part
                .parse()
                .map_err(|_| format!("Invalid cron token `{range_part}`"))?;
            if val < min || val > max {
                return Err(format!("Cron value `{val}` outside bounds [{min}, {max}]"));
            }
            (val, val)
        };

        let mut v = start;
        while v <= end {
            let idx = if wrap_sunday && v == 7 { 0 } else { v };
            if idx < allowed.len() {
                allowed[idx] = true;
            }
            v += step;
        }
    }

    if !allowed.iter().any(|&b| b) {
        return Err(format!("Cron field `{field}` matches no values"));
    }
    Ok(allowed)
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::TimeZone;

    #[test]
    fn parses_and_computes_next_weekly_monday_cron() {
        let sched = CronSchedule::parse("30 9 * * 1").expect("valid cron");
        // Sunday 2026-11-15 10:00 UTC -> next Monday 2026-11-16 09:30 UTC
        let from = Utc.with_ymd_and_hms(2026, 11, 15, 10, 0, 0).unwrap();
        let next = sched.next_after(from).expect("next monday");
        assert_eq!(next, Utc.with_ymd_and_hms(2026, 11, 16, 9, 30, 0).unwrap());
    }

    #[test]
    fn supports_step_ranges_and_sunday_7() {
        let sched = CronSchedule::parse("*/15 8-10 * * 7").expect("valid stepped cron");
        let sat = Utc.with_ymd_and_hms(2026, 11, 14, 23, 0, 0).unwrap();
        let next = sched.next_after(sat).expect("next sunday");
        assert_eq!(next, Utc.with_ymd_and_hms(2026, 11, 15, 8, 0, 0).unwrap());
    }

    #[test]
    fn rejects_invalid_cron_fields() {
        assert!(CronSchedule::parse("* * *").is_err());
        assert!(CronSchedule::parse("65 * * * *").is_err());
        assert!(CronSchedule::parse("*/0 * * * *").is_err());
        assert!(CronSchedule::parse("0 0 31 2 *").is_err() || validate_cron_expr("0 0 31 2 *").is_err());
    }
}
