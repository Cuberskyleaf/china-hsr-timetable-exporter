# -*- coding: utf-8 -*-
"""Low-frequency single-probe feasibility test for 12306 public endpoints.

Strictly read-only, 1-2 requests per endpoint with 1.5s pacing; no anti-bot bypass.
Saves structured results to reports/gtfs_tracking/probe_12306_20261226.json.
"""
from __future__ import annotations

import datetime
import json
import re
import time
from pathlib import Path

import requests

OUT = Path("reports/gtfs_tracking/probe_12306_20261226.json")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def main() -> None:
    report: dict = {
        "probed_at": datetime.datetime.now().isoformat(),
        "policy": "single read-only probe per endpoint, 1.5s pacing, no login, no anti-bot bypass",
        "endpoints": {},
    }
    sess = requests.Session()
    sess.headers.update({"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"})

    # 1. Station dictionary
    try:
        r = sess.get("https://kyfw.12306.cn/otn/resources/js/framework/station_name.js", timeout=15)
        recs = r.text.split("@")[1:] if r.ok else []
        report["endpoints"]["station_name_js"] = {
            "http_status": r.status_code,
            "bytes": len(r.content),
            "station_count": len(recs),
            "sample": recs[:2],
        }
    except Exception as exc:
        report["endpoints"]["station_name_js"] = {"error": str(exc)}
    time.sleep(1.5)

    # 2. train_list.js HEAD check
    try:
        r = sess.head("https://kyfw.12306.cn/otn/resources/js/query/train_list.js", timeout=15, allow_redirects=True)
        report["endpoints"]["train_list_js_head"] = {
            "http_status": r.status_code,
            "content_length": r.headers.get("Content-Length"),
            "content_type": r.headers.get("Content-Type"),
        }
    except Exception as exc:
        report["endpoints"]["train_list_js_head"] = {"error": str(exc)}
    time.sleep(1.5)

    # 3. leftTicket/init + queryG (2026-12-27 and 2026-12-28, BJP -> SHH)
    init_url = "https://kyfw.12306.cn/otn/leftTicket/init"
    sample_train = None
    try:
        r_init = sess.get(init_url, timeout=15)
        m_ep = re.search(r"var\s+CLeftTicketUrl\s*=\s*'([^']+)'", r_init.text)
        query_ep = m_ep.group(1) if m_ep else "leftTicket/queryG"
        report["endpoints"]["leftTicket_init"] = {
            "http_status": r_init.status_code,
            "cookies": list(sess.cookies.keys()),
            "detected_query_endpoint": query_ep,
        }
        time.sleep(1.5)

        for probe_date in ("2026-12-27", "2026-12-28"):
            q_url = f"https://kyfw.12306.cn/otn/{query_ep}"
            r_q = sess.get(
                q_url,
                params={
                    "leftTicketDTO.train_date": probe_date,
                    "leftTicketDTO.from_station": "BJP",
                    "leftTicketDTO.to_station": "SHH",
                    "purpose_codes": "ADULT",
                },
                headers={"Referer": init_url, "X-Requested-With": "XMLHttpRequest"},
                timeout=15,
            )
            entry = {"http_status": r_q.status_code, "url": q_url}
            try:
                j = r_q.json()
                rows = (j.get("data") or {}).get("result") or []
                prefixes: dict[str, int] = {}
                parsed_samples = []
                for line in rows:
                    f = line.split("|")
                    if len(f) >= 36:
                        code = f[3]
                        p0 = code[0] if code else "?"
                        prefixes[p0] = prefixes.get(p0, 0) + 1
                        if len(parsed_samples) < 3:
                            parsed_samples.append({
                                "train_no": f[2],
                                "code": code,
                                "from": f[6],
                                "to": f[7],
                                "start": f[8],
                                "arrive": f[9],
                                "duration": f[10],
                                "from_no": f[16],
                                "to_no": f[17],
                                "seat_types": f[35],
                                "yp_info_new_len": len(f[39]) if len(f) > 39 else 0,
                                "seat_discount_info": f[54] if len(f) > 54 else "",
                            })
                        if sample_train is None and f[2] and f[16] and f[17] and f[35]:
                            sample_train = {
                                "date": probe_date,
                                "train_no": f[2],
                                "code": code,
                                "from": f[6],
                                "to": f[7],
                                "from_no": f[16],
                                "to_no": f[17],
                                "seat_types": f[35],
                            }
                entry.update({
                    "status": j.get("status"),
                    "row_count": len(rows),
                    "prefixes": prefixes,
                    "samples": parsed_samples,
                })
            except Exception as exc:
                entry["parse_error"] = str(exc)
                entry["body_head"] = r_q.text[:200]
            report["endpoints"][f"leftTicket_query_{probe_date}"] = entry
            time.sleep(1.5)
    except Exception as exc:
        report["endpoints"]["leftTicket_init"] = {"error": str(exc)}

    # 4. queryByTrainNo (timetable / stops)
    if sample_train:
        try:
            r_st = sess.get(
                "https://kyfw.12306.cn/otn/czxx/queryByTrainNo",
                params={
                    "train_no": sample_train["train_no"],
                    "from_station_telecode": sample_train["from"],
                    "to_station_telecode": sample_train["to"],
                    "depart_date": sample_train["date"],
                },
                headers={"Referer": "https://kyfw.12306.cn/otn/czxx/init", "X-Requested-With": "XMLHttpRequest"},
                timeout=15,
            )
            st_entry = {"http_status": r_st.status_code, "sample_train": sample_train["code"]}
            try:
                j = r_st.json()
                stops = ((j.get("data") or {}).get("data")) or []
                st_entry.update({
                    "status": j.get("status"),
                    "stop_count": len(stops),
                    "first_stop": stops[0] if stops else None,
                    "last_stop": stops[-1] if stops else None,
                })
            except Exception as exc:
                st_entry["parse_error"] = str(exc)
                st_entry["body_head"] = r_st.text[:200]
            report["endpoints"]["queryByTrainNo"] = st_entry
        except Exception as exc:
            report["endpoints"]["queryByTrainNo"] = {"error": str(exc)}
        time.sleep(1.5)

        # 5. queryTicketPrice (seat prices)
        try:
            r_pr = sess.get(
                "https://kyfw.12306.cn/otn/leftTicket/queryTicketPrice",
                params={
                    "train_no": sample_train["train_no"],
                    "from_station_no": sample_train["from_no"],
                    "to_station_no": sample_train["to_no"],
                    "seat_types": sample_train["seat_types"],
                    "train_date": sample_train["date"],
                },
                headers={"Referer": init_url, "X-Requested-With": "XMLHttpRequest"},
                timeout=15,
            )
            pr_entry = {"http_status": r_pr.status_code, "sample_train": sample_train["code"]}
            try:
                j = r_pr.json()
                pr_entry.update({"status": j.get("status"), "data": j.get("data")})
            except Exception as exc:
                pr_entry["parse_error"] = str(exc)
                pr_entry["body_head"] = r_pr.text[:200]
            report["endpoints"]["queryTicketPrice"] = pr_entry
        except Exception as exc:
            report["endpoints"]["queryTicketPrice"] = {"error": str(exc)}

    OUT.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
