import os
import sqlite3
import subprocess
import sys
from pathlib import Path
import json

import pandas as pd
import streamlit as st


BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "scout_agent.db"
LOG_PATH = BASE_DIR / "scan.log"
RUN_SCRIPT = BASE_DIR / "run_scan.py"


def ensure_db_schema() -> None:
    """为旧数据库补齐新字段，避免 no such column 报错。"""
    if not DB_PATH.exists():
        return

    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.cursor()
        cur.execute("PRAGMA table_info(companies)")
        existing = {row[1] for row in cur.fetchall()}
        needed = {
            "team_score": "INTEGER",
            "business_score": "INTEGER",
            "product_score": "INTEGER",
            "market_score": "INTEGER",
            "risk_score": "INTEGER",
            "confidence": "INTEGER",
            "evidence": "TEXT",
        }
        for col, typ in needed.items():
            if col not in existing:
                cur.execute(f"ALTER TABLE companies ADD COLUMN {col} {typ}")
        conn.commit()
    finally:
        conn.close()


def read_top_companies(limit: int = 5) -> pd.DataFrame:
    """读取数据库中的高分公司。"""
    if not DB_PATH.exists():
        return pd.DataFrame()

    conn = sqlite3.connect(DB_PATH)
    try:
        query = """
        SELECT
            name, score, team_score, business_score, product_score, market_score, risk_score, confidence,
            tech_stack, summary, source_url, found_date, evidence
        FROM companies
        ORDER BY score DESC, id DESC
        LIMIT ?
        """
        return pd.read_sql_query(query, conn, params=(limit,))
    finally:
        conn.close()


def backfill_missing_explain_fields() -> tuple[bool, str]:
    """为历史数据补齐可解释字段默认值，避免页面出现大量 None。"""
    if not DB_PATH.exists():
        return False, "数据库文件不存在，无法补齐。"

    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.cursor()
        cur.execute(
            """
            UPDATE companies
            SET
                team_score = COALESCE(team_score, 5),
                business_score = COALESCE(business_score, 5),
                product_score = COALESCE(product_score, 5),
                market_score = COALESCE(market_score, 5),
                risk_score = COALESCE(risk_score, 5),
                confidence = COALESCE(confidence, 5),
                evidence = CASE
                    WHEN evidence IS NULL OR TRIM(evidence) = ''
                    THEN '["历史数据：尚未采集到结构化评分依据，请重新扫描以补全"]'
                    ELSE evidence
                END
            WHERE
                team_score IS NULL
                OR business_score IS NULL
                OR product_score IS NULL
                OR market_score IS NULL
                OR risk_score IS NULL
                OR confidence IS NULL
                OR evidence IS NULL
                OR TRIM(evidence) = ''
            """
        )
        changed = cur.rowcount
        conn.commit()
        return True, f"已补齐 {changed} 条历史记录。"
    except Exception as e:
        return False, f"补齐失败：{e}"
    finally:
        conn.close()


def read_recent_logs(lines: int = 80) -> str:
    """读取日志文件最后 N 行。"""
    if not LOG_PATH.exists():
        return "暂无日志文件。"

    content = LOG_PATH.read_text(encoding="utf-8", errors="ignore").splitlines()
    if not content:
        return "日志文件为空。"
    return "\n".join(content[-lines:])


def run_scan_once(max_results: int, max_candidates: int) -> tuple[bool, str]:
    """
    通过子进程运行扫描脚本。
    使用环境变量覆盖本轮参数，避免改动主脚本文件。
    """
    if not RUN_SCRIPT.exists():
        return False, f"未找到脚本：{RUN_SCRIPT}"

    env = os.environ.copy()
    env["SCOUT_MAX_RESULTS_PER_KEYWORD"] = str(max_results)
    env["SCOUT_MAX_CANDIDATES_PER_RUN"] = str(max_candidates)

    # 仅捕获输出预览，完整日志仍写入 scan.log
    try:
        result = subprocess.run(
            [sys.executable, str(RUN_SCRIPT)],
            cwd=str(BASE_DIR),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=3600,  # 最长等待 1 小时，防止意外挂住
        )
    except Exception as e:
        return False, f"执行失败：{e}"

    merged = (result.stdout or "") + ("\n" + result.stderr if result.stderr else "")
    preview = "\n".join(merged.strip().splitlines()[-40:]) if merged.strip() else "无控制台输出。"

    if result.returncode == 0:
        return True, preview
    return False, preview


def set_windows_schedule(hours: int) -> tuple[bool, str]:
    """创建或更新 Windows 计划任务。"""
    task_name = "AgentSecurityScout"
    cmd = (
        f'schtasks /Create /TN "{task_name}" /SC HOURLY /MO {hours} '
        f'/TR "cmd /c cd /d {BASE_DIR} && python run_scan.py >> scan.log 2>&1" /F'
    )
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, shell=True, timeout=120)
    except Exception as e:
        return False, f"设置定时任务失败：{e}"
    output = (result.stdout or "") + ("\n" + result.stderr if result.stderr else "")
    return result.returncode == 0, output.strip() or "无输出"


def query_schedule_status() -> str:
    """查询计划任务状态。"""
    task_name = "AgentSecurityScout"
    cmd = f'schtasks /Query /TN "{task_name}" /V /FO LIST'
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, shell=True, timeout=120)
    except Exception as e:
        return f"查询失败：{e}"
    output = (result.stdout or "") + ("\n" + result.stderr if result.stderr else "")
    return output.strip() or "无输出"


def run_scheduled_task_now() -> tuple[bool, str]:
    """立即触发一次计划任务。"""
    task_name = "AgentSecurityScout"
    cmd = f'schtasks /Run /TN "{task_name}"'
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, shell=True, timeout=120)
    except Exception as e:
        return False, f"触发失败：{e}"
    output = (result.stdout or "") + ("\n" + result.stderr if result.stderr else "")
    return result.returncode == 0, output.strip() or "无输出"


st.set_page_config(page_title="Agent Security Scout", layout="wide")
st.title("Agent Security 投资扫描工具")
st.caption("轻量网页版：立即扫描 / 查看 Top 公司 / 查看日志")
ensure_db_schema()

with st.sidebar:
    st.subheader("扫描参数")
    max_results = st.slider("每关键词抓取数", min_value=2, max_value=10, value=4, step=1)
    max_candidates = st.slider("每轮最多分析候选", min_value=5, max_value=30, value=12, step=1)
    schedule_hours = st.slider("自动扫描间隔（小时）", min_value=3, max_value=24, value=6, step=1)
    top_limit = st.slider("Top 展示数量", min_value=5, max_value=20, value=5, step=1)
    log_lines = st.slider("日志展示行数", min_value=20, max_value=300, value=80, step=10)

    st.markdown("---")
    st.write("环境检查")
    has_key = bool(os.getenv("DEEPSEEK_API_KEY", "").strip())
    st.write(f"- DEEPSEEK_API_KEY: {'已配置' if has_key else '未配置'}")
    st.write(f"- 脚本文件: {'存在' if RUN_SCRIPT.exists() else '缺失'}")
    st.write(f"- 数据库文件: {'存在' if DB_PATH.exists() else '缺失'}")
    st.write(f"- 日志文件: {'存在' if LOG_PATH.exists() else '缺失'}")

col1, col2 = st.columns([1, 1])

with col1:
    if st.button("立即扫描", type="primary", use_container_width=True):
        if not os.getenv("DEEPSEEK_API_KEY", "").strip():
            st.error("未检测到 DEEPSEEK_API_KEY，请先在系统环境变量中配置。")
        else:
            with st.spinner("扫描中，请稍候..."):
                ok, preview = run_scan_once(max_results=max_results, max_candidates=max_candidates)
            if ok:
                st.success("扫描完成。")
            else:
                st.error("扫描失败，请查看输出和日志。")
            st.text_area("本次运行输出预览（最后 40 行）", value=preview, height=300)

with col2:
    if st.button("刷新 Top 公司", use_container_width=True):
        st.session_state["refresh_top"] = True

st.subheader("自动扫描（Windows 计划任务）")
sch_col1, sch_col2, sch_col3 = st.columns([1, 1, 1])
with sch_col1:
    if st.button("设置/更新自动扫描", use_container_width=True):
        ok, msg = set_windows_schedule(schedule_hours)
        if ok:
            st.success(f"已设置每 {schedule_hours} 小时自动扫描。")
        else:
            st.error("设置失败，请检查权限或命令输出。")
        st.code(msg)
with sch_col2:
    if st.button("立即触发计划任务", use_container_width=True):
        ok, msg = run_scheduled_task_now()
        if ok:
            st.success("已触发计划任务。")
        else:
            st.error("触发失败。")
        st.code(msg)
with sch_col3:
    if st.button("查看计划任务状态", use_container_width=True):
        st.code(query_schedule_status())

fix_col1, fix_col2 = st.columns([1, 2])
with fix_col1:
    if st.button("补齐历史评分空值", use_container_width=True):
        ok, msg = backfill_missing_explain_fields()
        if ok:
            st.success(msg)
        else:
            st.error(msg)
with fix_col2:
    st.caption("说明：仅填充历史空值为默认分(5)与提示证据；要得到真实解释分，请重新扫描。")

top_df = read_top_companies(limit=top_limit)
st.subheader(f"当前评分 Top {top_limit}")
if top_df.empty:
    st.info("数据库暂无数据。请先点击“立即扫描”。")
else:
    # 页面展示友好化：空值显示“待补采”，避免用户误解为程序异常
    display_df = top_df.copy()
    for col in ["team_score", "business_score", "product_score", "market_score", "risk_score", "confidence"]:
        if col in display_df.columns:
            display_df[col] = display_df[col].apply(lambda x: "待补采" if pd.isna(x) else int(x))
    if "evidence" in display_df.columns:
        display_df["evidence"] = display_df["evidence"].apply(
            lambda x: "待补采" if (pd.isna(x) or str(x).strip() == "") else x
        )
    st.dataframe(display_df, use_container_width=True)

    with st.expander("查看可解释评分依据（点击展开）", expanded=False):
        explain_cols = [
            "name", "score", "team_score", "business_score", "product_score",
            "market_score", "risk_score", "confidence", "summary", "source_url", "evidence"
        ]
        st.dataframe(display_df[explain_cols], use_container_width=True)
        selected_name = st.selectbox("选择公司查看证据详情", top_df["name"].tolist())
        row = top_df[top_df["name"] == selected_name].iloc[0]
        raw_evidence = row.get("evidence", "[]")
        try:
            evidences = json.loads(raw_evidence) if isinstance(raw_evidence, str) else raw_evidence
        except Exception:
            evidences = [str(raw_evidence)]
        if not isinstance(evidences, list):
            evidences = [str(evidences)]
        st.write("**证据列表**")
        for idx, ev in enumerate(evidences, start=1):
            st.write(f"{idx}. {ev}")

st.subheader("最近日志")
st.code(read_recent_logs(lines=log_lines))
