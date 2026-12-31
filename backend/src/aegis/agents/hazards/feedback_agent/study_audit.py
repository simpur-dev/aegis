"""Check the research agent's actual citations against the data agent's delivery."""

from __future__ import annotations

from aegis.agents.hazards.literature import CITATION_CHECK, retrieve


def audit_study(data: dict, study: dict, hazard: str, event_id: str) -> dict:
    proc = data.get("processed_data") or {}
    env = (data.get("environment") or {}).get("offline") or {}
    events = proc.get("events") or []
    from aegis.agents.hazards.hazard_registry import HAZARD_CN_NAME

    if study["kind"] == "reconstruction":
        from aegis.agents.hazards.offline_assets import event_day

        events = [e for e in events if study.get("date") and event_day(e) == study["date"]]
    expected = sorted(events, key=lambda e: str(e.get("time") or ""), reverse=True)[:20]
    files = list(env.get("files", [])) + env.get("vectors", []) + env.get("inventory", [])
    if env.get("dem"):
        if "sources" in env["dem"]:
            files.extend({"file": t + ".hgt.gz", "sha256": row["sha256"]} for t, row in env["dem"]["sources"].items())
        else:
            files.append({"file": env["dem"]["tile"] + ".hgt.gz", "sha256": env["dem"]["sha256"]})
    if env.get("samples"):
        files.append({"file": env["samples"]["path"], "sha256": env["samples"]["sha256"]})
    if env.get("rain", {}).get("file"):
        files.append(env["rain"])
    digests = {s["file"]: s["sha256"] for s in files}
    checks = [
        (
            "研究区与灾种一致",
            study["region"] == data.get("region")
            and hazard == data.get("hazard_type")
            and study["hazard"] == HAZARD_CN_NAME.get(hazard)
            and (proc.get("region_filter") or {}).get("mode") == "spatial",
        ),
        (
            "事件编号和数量可追溯",
            study.get("event_count") == len(events)
            and len(study["timeline"]) == len(expected)
            and all(
                row.get("event_id") and all(row.get(k) == src.get(k) for k in ("event_id", "time", "latitude", "longitude", "source_name"))
                for row, src in zip(study["timeline"], expected, strict=True)
            ),
        ),
        (
            "资料版本一致",
            bool(env.get("version"))
            and env["version"] == study.get("version")
            and not env.get("issues")
            and bool(study["sources"])
            and all(len(str(s.get("sha256") or "")) == 64 and digests.get(s["file"]) == s["sha256"] for s in study["sources"]),
        ),
        (
            "跨区样本未参与现场定级",
            study.get("formal_grade") is None
            and not (study.get("reference") or {}).get("local")
            and not proc.get("is_mock")
            and not data.get("quantitative_ready"),
        ),
    ]
    if env.get("bibliography") or study.get("citations") or study.get("citation_status"):
        verified = retrieve(env, hazard, study["kind"])
        matches = bool(verified) and all(study.get(k) == v for k, v in verified.items())
        if not matches or verified.get("citation_status") != "unavailable":
            checks.append((CITATION_CHECK, matches and verified.get("citation_status") == "ready"))
    if env.get("inventory") or study.get("inventory"):
        checks.append(("辅助清单与主目录分列", study.get("inventory") == env.get("inventory") and study.get("event_count") == len(events)))
    if env.get("samples"):
        ref = study.get("reference") or {}
        sample = env["samples"]
        checks.append(
            ("正负样本数一致", ref.get("positive") == sample["event"]["count"] and ref.get("negative") == sample["non_event"]["count"])
        )
    if study.get("rain"):
        rain = study["rain"]
        checks.append(("降水时段与来源一致", rain == env.get("rain") and rain.get("date") == study.get("date")))
    if env.get("dem"):
        terrain = data.get("terrain") or {}
        if terrain.get("available"):
            if "sources" in env["dem"]:
                window = (terrain.get("coverage") or {}).get("mosaic") or {}
                actual = {t: row["sha256"] for t, row in window.get("tiles", {}).items()}
                cited = {row["file"].removesuffix(".hgt.gz"): row["sha256"] for row in study["sources"] if row["file"].endswith(".hgt.gz")}
                checks.append(
                    (
                        "拼接输入和全部引用逐片一致",
                        bool(actual)
                        and actual == cited == {t: row["sha256"] for t, row in env["dem"]["sources"].items()}
                        and study.get("terrain_window") == window
                        and window.get("valid") == terrain["data_quality"]["valid_cells"]
                        and study.get("terrain_manifest") == env["dem"]["supplement_sha256"],
                    )
                )
            checks.append(("地形瓦片与读取记录一致", terrain["dem"]["tile"] == env["dem"]["tile"] and terrain["dem"]["cache_hit"]))
    failed = [name for name, ok in checks if not ok]
    return {
        "hazard_type": hazard,
        "event_id": event_id,
        "status": "needs_review" if failed else "no_issues",
        "feedback_items": [{"type": "study_evidence", "message": name} for name in failed],
        "checks": [{"label": name, "passed": bool(ok)} for name, ok in checks],
        "summary": {"issue_count": len(failed), "needs_human_review_count": len(failed)},
        "manager_actions": [],
    }
