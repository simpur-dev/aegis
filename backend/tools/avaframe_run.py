"""AvaFrame 运行器（阶段 14：雪崩路线的方法演练）。

dam_break、scenario 和 sensitivity 使用独立环境中安装的 AvaFrame，分别输出
dambreak_result.json、avaArzl_result.json 和 avaArzl_sensitivity.json。
在 backend 目录用 AEGIS 环境核验以上三份结果并发布回执，无需重跑求解器。

    python tools/avaframe_run.py --mode verify --source data/avaframe_runs \
        --out data/avaframe_runs/avaframe_verification_report.json

【红线】
1. 本脚本是本项目自己的代码，**不执行**下载仓库里的任何代码；
   下载来的仓库/数据包只当**数据**用（DEM、释放区、配置文件）。
2. 产物一律标注为「情景模拟 / 求解器基准」，**不是**经过独立验证的场地级危险性结果，
   也不因为跑通就获得定量模型准入。
3. 参数、输入、输出路径全部写进结果 JSON，便于复核。
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path


def _prepare_case(source_dir: Path, work_dir: Path) -> Path:
    """把数据目录复制到工作目录（只复制数据文件，不复制任何代码）。"""
    if work_dir.exists():
        shutil.rmtree(work_dir)
    shutil.copytree(source_dir, work_dir)
    return work_dir


def _layout_avaframedata_event(source_dir: Path, work_dir: Path) -> list[str]:
    """把 AvaFrameData 的扁平事件目录整理成 AvaFrame 需要的 Inputs 结构。

    只做**文件归位**（DEM 放 Inputs/，释放区/卷吸区/阻力区放对应子目录），
    不改任何数据内容；归位规则写进结果，便于复核。
    """
    if work_dir.exists():
        shutil.rmtree(work_dir)
    inputs = work_dir / "Inputs"
    for sub in ("REL", "ENT", "RES", "SECREL", "POINTS", "LINES", "POLYGONS", "RELTH", "RASTERS", "CFGs"):
        (inputs / sub).mkdir(parents=True, exist_ok=True)
    (work_dir / "Outputs").mkdir(parents=True, exist_ok=True)
    (work_dir / "Work").mkdir(parents=True, exist_ok=True)

    rules = []
    for item in sorted(source_dir.iterdir()):
        if not item.is_file():
            continue
        name = item.name
        lower = name.lower()
        if lower.endswith((".asc", ".tif", ".tiff", ".prj")) and "dem" in lower:
            shutil.copy2(item, inputs / name)
            rules.append(f"{name} → Inputs/（DEM）")
        elif "release" in lower or lower.startswith("rel"):
            shutil.copy2(item, inputs / "REL" / name)
            rules.append(f"{name} → Inputs/REL/")
        elif "entrain" in lower:
            shutil.copy2(item, inputs / "ENT" / name)
            rules.append(f"{name} → Inputs/ENT/")
        elif "forest" in lower or "resist" in lower:
            shutil.copy2(item, inputs / "RES" / name)
            rules.append(f"{name} → Inputs/RES/")
    return rules


def _apply_overrides(ini_path: Path, overrides: list[str]) -> list[str]:
    """按 `SECTION:KEY=VALUE` 改写工作副本里的配置，并返回实际改动清单。

    改动只作用于**工作副本**，原数据不动；改动内容会写进结果 JSON 供复核。
    """
    if not overrides:
        return []
    from configupdater import ConfigUpdater

    updater = ConfigUpdater()
    updater.read(str(ini_path))
    applied = []
    for item in overrides:
        section, _, rest = item.partition(":")
        key, _, value = rest.partition("=")
        updater[section][key].value = value
        applied.append(f"{section}:{key}={value}")
    updater.update_file()
    return applied


def run_dam_break(case_dir: Path, out_json: Path, overrides: list[str] | None = None) -> dict:
    """溃坝解析解对照：com1DFA 数值解 vs 解析解，输出误差指标。"""
    from avaframe.ana1Tests import damBreak
    from avaframe.com1DFA import com1DFA
    from avaframe.in3Utils import cfgUtils, logUtils
    from avaframe.in3Utils import fileHandlerUtils as fU

    cfgMain = cfgUtils.getGeneralConfig()
    cfgMain["MAIN"]["avalancheDir"] = str(case_dir)
    logUtils.initiateLogger(str(case_dir), "aegisDamBreak")

    dam_cfg = case_dir / "Inputs" / "damBreak_com1DFACfg.ini"
    applied = _apply_overrides(dam_cfg, overrides or [])
    out_dir = case_dir / "Outputs" / "ana1Tests"
    fU.makeADir(out_dir)

    cfg = cfgUtils.getModuleConfig(com1DFA, fileOverride=dam_cfg)
    started = time.time()
    _dem, _plotDict, _reportDictList, simDF = com1DFA.com1DFAMain(cfgMain, cfgInfo=dam_cfg)
    elapsed = time.time() - started

    sol = damBreak.damBreakSol(str(case_dir), cfgMain, cfg, out_dir)
    simDF, _ = cfgUtils.readAllConfigurationInfo(str(case_dir))
    simDF = damBreak.postProcessDamBreak(str(case_dir), cfgMain, cfg, simDF, sol, out_dir)

    metrics = {}
    for column in ("hErrorL2", "vhErrorL2", "hErrorLMax", "vhErrorLMax", "nPart", "aPPK", "nPPK0"):
        if column in simDF.columns:
            values = simDF[column].tolist()
            metrics[column] = values

    result = {
        "route": "avalanche",
        "model": "AvaFrame com1DFA（密流层）",
        "run_kind": "solver_benchmark",
        "case": "avaDamBreak（斜面溃坝解析解对照）",
        "case_dir": str(case_dir),
        "config": str(dam_cfg),
        "config_overrides": applied,
        "elapsed_seconds": round(elapsed, 1),
        "sim_rows": len(simDF),
        "metrics": metrics,
        "note": "这是**求解器基准验证**（数值解与解析解对照），不是场地级危险性结果；通过基准不等于模型已标定或已验证。",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def run_scenario(case_dir: Path, out_json: Path, layout_rules: list[str] | None = None) -> dict:
    """真实事件情景模拟（不做任何参数标定，结果仅为情景）。"""
    from avaframe.com1DFA import com1DFA
    from avaframe.in3Utils import cfgUtils, logUtils

    cfgMain = cfgUtils.getGeneralConfig()
    cfgMain["MAIN"]["avalancheDir"] = str(case_dir)
    logUtils.initiateLogger(str(case_dir), "aegisScenario")

    started = time.time()
    _dem, _plotDict, _reportDictList, simDF = com1DFA.com1DFAMain(cfgMain)
    elapsed = time.time() - started

    result = {
        "route": "avalanche",
        "model": "AvaFrame com1DFA（密流层）",
        "run_kind": "scenario_simulation",
        "case": case_dir.name,
        "case_dir": str(case_dir),
        "input_layout": layout_rules or [],
        "elapsed_seconds": round(elapsed, 1),
        "sim_rows": len(simDF) if simDF is not None else 0,
        "sim_columns": list(simDF.columns)[:40] if simDF is not None else [],
        "note": "这是**情景模拟**：参数取软件默认/数据自带配置，未做场地标定，结果不得当作经过独立验证的场地级危险性结论。",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def verification_report(source: Path) -> dict:
    """从三份求解器输出重建证据。缺结果、空峰值或未收敛时拒绝出具通过回执。"""
    import hashlib
    import math

    from aegis.agents.hazards.route_inputs import assess_site_inputs

    hashes: dict[str, str] = {}

    def load(filename: str, expected: str) -> dict:
        raw = (source / filename).read_bytes()
        data = json.loads(raw)
        if data.get("run_kind") != expected or data.get("route") != "avalanche":
            raise ValueError(f"{filename} 不是本次验证所需的雪崩求解器输出")
        hashes[filename] = hashlib.sha256(raw).hexdigest()
        return data

    dam = load("dambreak_result.json", "solver_benchmark")
    event = load("avaArzl_result.json", "scenario_simulation")
    sensitivity = load("avaArzl_sensitivity.json", "parameter_sensitivity")
    columns = dam["metrics"]
    rows = []
    for particles, h, vh in zip(columns["nPart"], columns["hErrorL2"], columns["vhErrorL2"], strict=True):
        if not all(math.isfinite(value) for value in (particles, h, vh)) or particles <= 0 or min(h, vh) < 0:
            raise ValueError("溃坝基准包含无效粒子数或误差")
        rows.append({"particles": particles, "h_error_L2": h, "vh_error_L2": vh})
    rows.sort(key=lambda row: row["particles"])
    if len(rows) != dam["sim_rows"] or len({row["particles"] for row in rows}) < 3:
        raise ValueError("至少需要三档不同粒子数，且误差表必须覆盖每次求解")
    if any(rows[-1][key] >= rows[0][key] for key in ("h_error_L2", "vh_error_L2")):
        raise ValueError("加密粒子后端点误差未降低，不能认定基准通过")
    if not event.get("sim_rows") or not event.get("input_layout"):
        raise ValueError("缺失事件情景结果或原件布局")
    runs = sensitivity["runs"]
    variants = {tuple(sorted(run["overrides"])) for run in runs}
    if len(variants) < 3:
        raise ValueError("至少需要三种不同的参数组合")
    for run in runs:
        if not run["metrics"]:
            raise ValueError(f"{run['variant']} 缺少峰值栅格")
        for metrics in run["metrics"]:
            peak = metrics["max_peak_flow_thickness_m"]
            if not math.isfinite(peak) or peak <= 0:
                raise ValueError(f"{run['variant']} 峰值流深无效")
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "input_sha256": hashes,
        "verification_levels": {
            "installation_and_run": "已验证，完成溃坝求解和奥地利 Arzl 事件情景模拟",
            "benchmark_validation": "已验证，最高粒子数的流深和动量 L2 误差均低于最低粒子数",
            "tibet_site_level_validation": "未验证，未使用当地独立观测进行校核",
        },
        "rule": "求解器基准通过 ≠ 西藏场地级验证通过",
        "benchmark_dam_break": {"convergence": rows, "overrides": dam.get("config_overrides", [])},
        "scenario_avaArzl": {"runs": event["sim_rows"], "input_layout": event["input_layout"]},
        "sensitivity_avaArzl": {"rows": runs},
        "tibet_site_inputs": assess_site_inputs("avalanche", "tibet"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AvaFrame 运行器（阶段 14）")
    parser.add_argument("--mode", choices=("dam_break", "scenario", "sensitivity", "verify"), required=True)
    parser.add_argument(
        "--layout",
        choices=("copy", "avaframedata"),
        default="copy",
        help="copy=原样复制；avaframedata=把扁平事件目录整理成 Inputs 结构",
    )
    parser.add_argument("--source", required=True, help="输入数据目录；verify 模式指向三份求解输出所在目录")
    parser.add_argument("--work", help="工作目录（会被清空重建）")
    parser.add_argument("--out", required=True, help="结果 JSON 路径")
    parser.add_argument("--variants", help="敏感性变体 JSON 文件（mode=sensitivity 时必填）")
    parser.add_argument(
        "--set",
        action="append",
        default=[],
        dest="overrides",
        help="改写工作副本配置，如 GENERAL:iniStep=False（会记进结果 JSON）",
    )
    args = parser.parse_args(argv)

    source = Path(args.source).resolve()
    if args.mode == "verify":
        import tempfile

        result = verification_report(source)
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False, mode="w", encoding="utf-8") as handle:
            handle.write(data)
        Path(handle.name).replace(target)
        return 0
    if not args.work:
        parser.error("运行求解器时请提供独立的 --work 工作目录")
    work_path = Path(args.work).resolve()
    layout_rules: list[str] = []
    if args.layout == "avaframedata":
        layout_rules = _layout_avaframedata_event(source, work_path)
        work = work_path
    else:
        work = _prepare_case(source, work_path)
    out_json = Path(args.out).resolve()

    if args.mode == "dam_break":
        result = run_dam_break(work, out_json, args.overrides)
    elif args.mode == "sensitivity":
        variants = json.loads(Path(args.variants).read_text(encoding="utf-8"))
        result = run_sensitivity(work, out_json, variants)
    else:
        result = run_scenario(work, out_json, layout_rules)
    summary = {k: result[k] for k in ("run_kind", "case") if k in result}
    if "runs" in result:
        summary["variants"] = len(result["runs"])
    print(json.dumps(summary, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------- 峰值产物分析
def read_asc(path: Path):
    """读 ESRI ASCII 栅格（表头 + numpy 数组）。"""
    import numpy as np

    header: dict[str, float] = {}
    with path.open(encoding="utf-8", errors="replace") as handle:
        for _ in range(6):
            line = handle.readline()
            if not line:
                break
            parts = line.split()
            if len(parts) == 2:
                try:
                    header[parts[0].lower()] = float(parts[1])
                except ValueError:
                    header[parts[0].lower()] = float("nan")
        data = np.loadtxt(handle)
    return header, data


def peak_metrics(case_dir: Path) -> list[dict]:
    """对每个模拟的峰值栅格算指标（与 DEM 同网格时给出最低到达高程）。"""
    import numpy as np

    peak_dir = case_dir / "Outputs" / "com1DFA" / "peakFiles"
    dem_path = None
    for candidate in (case_dir / "Inputs").glob("*.asc"):
        dem_path = candidate
        break
    dem = None
    if dem_path is not None:
        _dem_header, dem = read_asc(dem_path)

    results: list[dict] = []
    for pft_path in sorted(peak_dir.glob("*_pft.asc")):
        sim_name = pft_path.name[: -len("_pft.asc")]
        header, pft = read_asc(pft_path)
        cell = float(header.get("cellsize") or 0.0)
        valid = np.isfinite(pft) & (pft > 0)
        affected = valid & (pft >= 0.1)
        metrics = {
            "simulation": sim_name,
            "cellsize_m": cell,
            "max_peak_flow_thickness_m": round(float(np.nanmax(pft[valid])) if valid.any() else 0.0, 3),
            "area_pft_ge_0p1_m2": round(float(affected.sum()) * cell * cell, 1) if cell else None,
            "area_pft_ge_1p0_m2": round(float((valid & (pft >= 1.0)).sum()) * cell * cell, 1) if cell else None,
        }
        pfv_path = peak_dir / f"{sim_name}_pfv.asc"
        if pfv_path.exists():
            _, pfv = read_asc(pfv_path)
            ok = np.isfinite(pfv) & (pfv > 0)
            metrics["max_peak_flow_velocity_m_s"] = round(float(np.nanmax(pfv[ok])) if ok.any() else 0.0, 3)
        if dem is not None and dem.shape == pft.shape:
            reached = dem[affected]
            reached = reached[np.isfinite(reached) & (reached > -9000)]
            if reached.size:
                metrics["lowest_elevation_reached_m"] = round(float(reached.min()), 1)
                metrics["highest_elevation_affected_m"] = round(float(reached.max()), 1)
        results.append(metrics)
    return results


def run_sensitivity(case_dir: Path, out_json: Path, variants: list[dict]) -> dict:
    """按参数变体逐个重跑，收集峰值指标（**情景敏感性分析，不是标定**）。"""
    from avaframe.com1DFA import com1DFA
    from avaframe.in3Utils import cfgUtils, logUtils

    cfg_main = cfgUtils.getGeneralConfig()
    cfg_main["MAIN"]["avalancheDir"] = str(case_dir)
    logUtils.initiateLogger(str(case_dir), "aegisSensitivity")

    runs: list[dict] = []
    for variant in variants:
        name = variant["name"]
        overrides = variant.get("overrides") or []
        # 每个变体先清空输出目录，保证下面收集的峰值栅格只属于当前变体。
        # 不用 AvaFrame 的 cleanSingleAvaDir：它会删正在写的日志文件（Windows 句柄占用）。
        for folder in ("Outputs/com1DFA", "Work"):
            target = case_dir / folder
            if target.exists():
                shutil.rmtree(target, ignore_errors=True)

        # 变体直接改**内存里的配置对象**再传给 com1DFAMain：
        # 实测发现写 Inputs/local_com1DFACfg.ini 不会被读取（getModuleConfig 仍返回默认配置），
        # 只有把 ConfigParser 作为 cfgInfo 传进去才会生效。
        cfg_variant = cfgUtils.getModuleConfig(com1DFA, toPrint=False)
        applied: list[str] = []
        for item in overrides:
            section, _, rest = item.partition(":")
            key, _, value = rest.partition("=")
            if section not in cfg_variant:
                raise KeyError(f"配置里没有 {section} 段")
            cfg_variant[section][key] = value
            applied.append(f"{section}:{key}={value}")

        started = time.time()
        com1DFA.com1DFAMain(cfg_main, cfgInfo=cfg_variant)
        elapsed = time.time() - started
        runs.append(
            {
                "variant": name,
                "description": variant.get("description", ""),
                "overrides": applied,
                "elapsed_seconds": round(elapsed, 1),
                "metrics": peak_metrics(case_dir),
            }
        )

    result = {
        "route": "avalanche",
        "model": "AvaFrame com1DFA",
        "run_kind": "parameter_sensitivity",
        "case": case_dir.name,
        "case_dir": str(case_dir),
        "runs": runs,
        "note": "这是**参数敏感性分析**：同一事件、同一地形，只改参数看结果变化范围；不是标定，也不是场地级危险性结论。",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def _apply_overrides_to_case(case_dir: Path, overrides: list[str]) -> list[str]:
    """把 `SECTION:KEY=VALUE` 写进工作副本的 `Inputs/local_com1DFACfg.ini`。

    AvaFrame 的配置优先级里 `local_com1DFACfg.ini` 会被自动读取；每个变体都从**包默认配置**
    重新拷贝一份再改，避免上一个变体的改动残留。
    """
    import avaframe

    default_cfg = Path(avaframe.__file__).parent / "com1DFA" / "com1DFACfg.ini"
    local_cfg = case_dir / "Inputs" / "local_com1DFACfg.ini"
    local_cfg.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(default_cfg, local_cfg)
    applied = [f"local_com1DFACfg.ini:{item}" for item in _apply_overrides(local_cfg, overrides)]
    return applied


if __name__ == "__main__":
    sys.exit(main())
