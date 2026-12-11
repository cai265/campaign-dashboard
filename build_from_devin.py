#!/usr/bin/env python3
"""Refresh index.html and feed.html from the Devin CSV export (Python stdlib)."""

import argparse
import csv
import json
import re
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit


ROOT = Path(__file__).resolve().parent
PUMP = "Pumpfun World Order"
ROSTERS = {
    "Entropy": ["Bruce Yang", "Vato Sikharulidze"],
    "Gacha": ["Ann Sun", "Bruce Yang"],
    "Krea AI": ["Madison Crook", "Wendy Yuan", "Sasha Junussov"],
    "Liquid App": ["Lukas Kamrud", "Shariq Malik"],
    "Nansen AI": ["Lewis Carr"],
    PUMP: ["Alex Nguyen", "Spencer Besch"],
    "Polymarket": ["Ryan Ho"],
}
CAMPAIGNS = [*ROSTERS, "Fomo/LP", "Foundable", "RIPEM"]
PUMP_CREATORS = {
    "Alex Nguyen": (
        "Zoran Hussain, Andy Abreu, Ike Taraszewski, Landen Vickers, Paulina Presiga, "
        "Dylan Fitzpatrick, Zach Golden, Victor Argolo, Syler Mabe, Ryder Peralta, "
        "William Reid, Rylan Livingston, Christian Heredia, Adam Elnagdy"
    ),
    "Spencer Besch": (
        "Youngwoo Kim, Calvin Miller, Kyle Lingad, Logan Donikowski, Kalyn Phan, "
        "Andy Pho, Spinder Jeet Kour, Aidan Hsieh, Andrew Yu, Malachi Morgan, "
        "McKenzie Sciarretti, Nate Suryabudi, Isaiah Rodriguez, Frederick Ceccacci IV, "
        "Tyler Maher, Madeleine Simoneaux, Max Ogden, Kian Arasteh, Andrew Tar, Derek Sanchez"
    ),
}
PUMP_COACH = {
    creator.casefold(): coach
    for coach, creators in PUMP_CREATORS.items()
    for creator in creators.split(", ")
}
INSTAGRAM = re.compile(r"https://(?:www\.)?instagram\.com/")
MEDIA = re.compile(r"https://cdn\.launchpointhq\.com/[A-Za-z0-9_./-]+\.mp4")
EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}")
HIT_HOSTS = {"www.instagram.com", "instagram.com", "www.tiktok.com",
             "www.facebook.com", "www.youtube.com"}
MODE_LABELS = {
    "campaign_link": "One link",
    "creator_referral_with_fallback": "Creator referral links",
}
TIMING_LABELS = {
    "ai": "AI chooses when to send the link.",
    "first_message": "Link in the first message.",
    "after_tap": "Link after the recipient taps.",
    "after_reply": "Link after the recipient replies.",
}


def read_csv(directory, name, dates):
    with (directory / (name + ".csv")).open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    for row in rows:
        if row["campaign"] == "RIPEM (PICKEM)":
            row["campaign"] = "RIPEM"
        if row["campaign"] not in CAMPAIGNS:
            raise ValueError(f"Unexpected campaign in {name}.csv")
        for column in ("date_et", "week_start_et", "week_end_et", "published_at_et"):
            if column in row and row[column]:
                dates.add(date.fromisoformat(row[column][:10]))
    return rows


def number(value):
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return float(value)


def clean(value):
    return EMAIL.sub("[redacted]", value.strip())


def coach_name(value):
    value = clean(value)
    if not value or value.casefold() in {"unassigned", "no coach"}:
        return "no coach"
    return "ALL" if value.casefold() == "all" else value


def creator_coach(campaign, creator, coach):
    if campaign == PUMP:
        return PUMP_COACH.get(creator.casefold(), "no coach")
    return coach_name(coach)


def column_values(row, columns):
    return [number(row[column]) for column in columns.split()]


def group_rows(rows, *keys):
    return {tuple(row[key] for key in keys): row for row in rows}


def week_range(start, end, separator=" to "):
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    left = f"{first:%b} {first.day}"
    right = str(last.day) if first.month == last.month else f"{last:%b} {last.day}"
    return left + separator + right


def safe_url(value, hosts=None):
    """Remove tracking, referral parameters, credentials and fragments."""
    try:
        parts = urlsplit(value)
    except ValueError:
        return ""
    if parts.scheme != "https" or not parts.hostname or parts.netloc != parts.hostname:
        return ""
    if hosts is not None and parts.hostname not in hosts:
        return ""
    path = unquote(parts.path)
    if EMAIL.search(path) or re.search(r"/(?:ref|referral|invite|code)(?:/|$)", path, re.I):
        return ""
    query = [(key, val) for key, val in parse_qsl(parts.query)
             if parts.hostname == "www.youtube.com" and key == "v"
             and re.fullmatch(r"[A-Za-z0-9_-]{11}", val)]
    return urlunsplit(("https", parts.hostname, parts.path, urlencode(query), ""))


def daily_data(read):
    dashboard = read("dashboard_daily_views_gained")
    days = sorted({row["date_et"] for row in dashboard})
    if len(days) < 28:
        raise ValueError("Expected at least 28 days of dashboard data")
    perf = group_rows(dashboard, "campaign", "date_et")
    earned = group_rows(read("earned_by_post_date"), "campaign", "date_et")
    active = group_rows(read("daily_active_creators_dm_optins"), "campaign", "date_et")
    sources = {"views": (perf, "views_gained"), "posts": (perf, "posts_published"),
               "earn": (earned, "earned_usd"), "pay": (earned, "earned_usd"),
               "act": (active, "active_creators"), "oi": (active, "dm_opt_ins")}
    camps = {}
    for campaign in CAMPAIGNS:
        camp = {key: [number(source.get((campaign, day), {}).get(column)) for day in days]
                for key, (source, column) in sources.items()}
        camp["cl"] = [None] * len(days)
        camps[campaign] = camp
    return days, camps


def weekly_data(read):
    cpm = read("true_cpm_by_publish_week")
    import datetime as _dt
    _span = lambda wk: (_dt.date.fromisoformat(wk[1]) - _dt.date.fromisoformat(wk[0])).days
    all_weeks = sorted({(row["week_start_et"], row["week_end_et"]) for row in cpm})
    weeks = [wk for wk in all_weeks if _span(wk) == 6]
    partial = [wk for wk in all_weeks if _span(wk) != 6]
    if len(weeks) != 6:
        raise ValueError("Expected six full CPM weeks")
    cpm = group_rows(cpm, "campaign", "week_start_et")
    t10 = group_rows(read("creators_10k_by_publish_week"), "campaign", "week_start_et", "week_end_et")
    rolling = {campaign: (start, end) for campaign, start, end in t10 if (start, end) not in weeks and (start, end) not in partial and _span((start, end)) > 7}
    w, creators = {}, {}
    for campaign in CAMPAIGNS:
        w[campaign] = [column_values(cpm[campaign, start], "posts earned_usd lifetime_views")
                       for start, _ in weeks + partial if (campaign, start) in cpm]
        week_rows = [t10[(campaign, *week)] for week in weeks]
        month = t10[(campaign, *rolling[campaign])]
        counts = "creators_posted creators_with_10k_video"
        creators[campaign] = {
            "w": [column_values(row, counts) for row in week_rows],
            "wn": [clean(name) for name in week_rows[-1]["creator_names"].split(";") if name.strip()],
            "m": column_values(month, counts),
            "mn": [clean(name) for name in month["creator_names"].split(";") if name.strip()],
        }
    weekly_data.partial = partial
    return weeks, w, creators


def paired_data(rows, weeks, label, fields, empty):
    groups = {campaign: {} for campaign in CAMPAIGNS}
    week_index = {start: i for i, (start, _) in enumerate(weeks[-2:])}
    for row in rows:
        if row["week_start_et"] not in week_index:
            continue
        name = label(row)
        pair = groups[row["campaign"]].setdefault(name, [empty.copy(), empty.copy()])
        pair[week_index[row["week_start_et"]]] = {
            key: number(row[column]) for key, column in fields.items()
        }
    return groups


def hit_data(read, weeks):
    rows = read("hit_rate_by_week")
    hit_weeks = sorted({(row["week_start_et"], row["week_end_et"]) for row in rows})
    if len(hit_weeks) != 7 or hit_weeks[:6] != weeks:
        raise ValueError("Expected the six CPM weeks and one partial hit-rate week")
    week_index = {start: i for i, (start, _) in enumerate(hit_weeks)}
    hits = {campaign: {} for campaign in CAMPAIGNS}
    for row in rows:
        values = hits[row["campaign"]].setdefault(coach_name(row["coach"]),
                                                   [[0] * 5 for _ in hit_weeks])
        values[week_index[row["week_start_et"]]] = column_values(
            row, "unique_videos u_0_1k u_1k_10k u_10k_100k u_100k_plus"
        )
    top = {campaign: [] for campaign in CAMPAIGNS}
    for row in read("hits_100k"):
        campaign, creator = row["campaign"], clean(row["creator"])
        top[campaign].append([creator, creator_coach(campaign, creator, row["coach"]),
                              number(row["lifetime_views"]), safe_url(row["url"], HIT_HOSTS)])
    for campaign in CAMPAIGNS:
        hits[campaign]["top"] = sorted(top[campaign], key=lambda row: row[2], reverse=True)
    return hit_weeks, hits


def instagram_data(read):
    accounts = {campaign: {} for campaign in CAMPAIGNS}
    feed = []
    for row in sorted(read("instagram_posts_media"), key=lambda row: row["published_at_et"], reverse=True):
        campaign = row["campaign"]
        creator, handle = clean(row["creator_name"]), clean(row["ig_handle"])
        coach = creator_coach(campaign, creator, row["coach"])
        published = datetime.fromisoformat(row["published_at_et"]).isoformat(" ", timespec="minutes")
        post = safe_url(row["post_url"]) if INSTAGRAM.match(row["post_url"]) else ""
        metrics = column_values(row, "lifetime_views likes comments earned_usd")
        media_type = clean(row["format"])
        account = accounts[campaign].setdefault(handle, {"h": handle, "n": creator, "c": coach, "p": []})
        account["p"].append([published, post, *metrics, media_type])
        media = row["media_url"]
        if post and MEDIA.fullmatch(media):
            feed.append([campaign, handle, creator, coach, published, post, *metrics,
                         media_type, media, clean(row["format_name"]) or "No format"])
    return {campaign: list(group.values()) for campaign, group in accounts.items()}, feed


def dm_data(read):
    data = {}
    for row in read("dm_setup_by_campaign"):
        enabled = row["comment_dm_enabled"] == "true"
        mode, _, timing = row["link_mode"].partition(":")
        data[row["campaign"]] = {
            "kw": ", ".join(clean(keyword) for keyword in row["keywords"].split(";") if keyword.strip())
            if enabled else None,
            "mode": MODE_LABELS.get(mode, "Off" if not enabled else ""),
            "link": safe_url(row["fallback_url"]),
            "bonus": number(row["referral_bonus_usd"]),
            "refs": number(row["referrals_all_time"]),
            "paid": number(row["referral_bounty_paid_usd"]),
            "sent": number(row["dm_links_sent_7d"]),
            "clicks": number(row["dm_link_clicks_7d"]),
            "note": TIMING_LABELS.get(timing, ""),
            "cr": [],
        }
    for row in read("creator_dm_status"):
        campaign, creator = row["campaign"], clean(row["creator"])
        data[campaign]["cr"].append([
            creator, creator_coach(campaign, creator, row["coach"]),
            int(row["ig_connected"] == "true"), int(row["dm_automation_on"] == "true"),
            number(row["posts_7d"]),
        ])
    return data


def build(directory):
    export_dates = set()

    def read(name):
        return read_csv(directory, name, export_dates)

    days, camps = daily_data(read)
    weeks, w, t10 = weekly_data(read)
    coach_fields = {"p": "posts_published", "u": "unique_videos", "e": "earned_usd",
                    "v": "lifetime_views", "b0": "uniq_0_1k", "b1": "uniq_1k_10k",
                    "b2": "uniq_10k_plus", "dm": "dm_optins"}
    coaches = paired_data(read("coach_view_unique_by_publish_week"), weeks,
                          lambda row: coach_name(row["coach"]), coach_fields,
                          dict.fromkeys(coach_fields, 0) | {"dm": None})
    co = {campaign: [{"coach": name, "w": pair} for name, pair in group.items() if name != "ALL"]
          for campaign, group in coaches.items()}
    format_fields = {"p": "posts", "u": "unique_videos", "v": "lifetime_views",
                     "avg": "avg_views_per_unique_video", "med": "median_views",
                     "k10": "videos_10k_plus", "e": "earned_usd"}
    formats = paired_data(read("formats_by_week"), weeks,
                          lambda row: clean(row["format_name"]) or "No format", format_fields,
                          dict.fromkeys(format_fields, 0) | {"avg": None, "med": None})
    fmt = {campaign: [{"f": name, "w": pair} for name, pair in group.items()]
           for campaign, group in formats.items()}
    hit_weeks, hr = hit_data(read, weeks)
    ig, feed = instagram_data(read)
    dm = dm_data(read)
    rosters = {
        campaign: ROSTERS.get(campaign, sorted(
            ({row["coach"] for row in co[campaign]} | set(hr[campaign])
             | {row[1] for row in dm[campaign]["cr"]} | {row["c"] for row in ig[campaign]})
            - {"ALL", "no coach", "top"}
        ))
        for campaign in CAMPAIGNS
    }
    return {
        "dates": days, "camps": camps, "W": w, "WK": [week_range(*week) for week in weeks] + [week_range(*week) + " so far" for week in getattr(weekly_data, "partial", [])],
        "T10": t10, "CO": co, "IG": ig, "FMT": fmt, "DM": dm, "HR": hr,
        "HRW": [week_range(*week, separator="–") for week in hit_weeks],
        "HRRange": week_range(weeks[0][0], weeks[-1][1]),
        "HitRange": week_range(hit_weeks[0][0], hit_weeks[-1][1]),
        "rosters": rosters, "order": CAMPAIGNS, "exportDate": max(export_dates).isoformat(),
    }, feed


def replace_assignment(html, variable, value):
    payload = json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    # These sequences keep user-supplied strings inert in an HTML script element.
    for character, escape in (("<", r"\u003c"), (">", r"\u003e"), ("&", r"\u0026")):
        payload = payload.replace(character, escape)
    pattern = rf"(?m)^{re.escape(variable)}=[^\r\n]*;"
    result, count = re.subn(pattern, lambda _: f"{variable}={payload};", html)
    if count != 1:
        raise ValueError(f"Expected one embedded assignment for {variable}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_dir", nargs="?", type=Path, default=ROOT.parent / "devin")
    args = parser.parse_args()
    dashboard, feed = build(args.csv_dir)
    index = ROOT / "index.html"
    feed_page = ROOT / "feed.html"
    index_html = replace_assignment(index.read_text(encoding="utf-8"), "window.J", dashboard)
    feed_html = replace_assignment(feed_page.read_text(encoding="utf-8"), "const P", feed)
    feed_html = replace_assignment(feed_html, "const FMT", dashboard["FMT"])
    feed_html = replace_assignment(feed_html, "const ORDER", dashboard["order"])
    index.write_text(index_html, encoding="utf-8")
    feed_page.write_text(feed_html, encoding="utf-8")


if __name__ == "__main__":
    main()
