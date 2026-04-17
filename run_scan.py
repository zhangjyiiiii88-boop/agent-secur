import json
import os
import re
import sqlite3
import traceback
from datetime import datetime
from urllib.parse import quote_plus
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

import pandas as pd
from ddgs import DDGS
from openai import OpenAI


# ===== 基础配置（老电脑友好） =====
DB_PATH = "scout_agent.db"
LOG_PATH = "scan.log"
MODEL_NAME = "deepseek-chat"
MAX_RESULTS_PER_KEYWORD = int(os.getenv("SCOUT_MAX_RESULTS_PER_KEYWORD", "4"))
# 每轮最多分析多少候选，控制 API 调用量和机器负载
MAX_CANDIDATES_PER_RUN = int(os.getenv("SCOUT_MAX_CANDIDATES_PER_RUN", "12"))

SEARCH_KEYWORDS = [
    "Agent security startup funding",
    "AI agent security company",
    "LLM agent security platform",
    "autonomous agent cyber security startup",
    "AI red teaming agent startup",
    "agentic AI security investment",
]


def log(msg: str) -> None:
    """同时打印到控制台和日志文件。"""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{now}] {msg}"
    print(line)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def init_db(db_path: str = DB_PATH) -> None:
    """初始化数据库和 companies 表。"""
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS companies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE,
            tech_stack TEXT,
            score INTEGER,
            summary TEXT,
            source_url TEXT,
            found_date TEXT
        )
        """
    )
    # 为可解释评分补充字段（兼容历史数据库）
    _ensure_column(cur, "team_score", "INTEGER")
    _ensure_column(cur, "business_score", "INTEGER")
    _ensure_column(cur, "product_score", "INTEGER")
    _ensure_column(cur, "market_score", "INTEGER")
    _ensure_column(cur, "risk_score", "INTEGER")
    _ensure_column(cur, "confidence", "INTEGER")
    _ensure_column(cur, "evidence", "TEXT")

    conn.commit()
    conn.close()


def _ensure_column(cur: sqlite3.Cursor, column_name: str, column_type: str) -> None:
    """若字段不存在则补充，保证老库可平滑升级。"""
    cur.execute("PRAGMA table_info(companies)")
    existing = {row[1] for row in cur.fetchall()}
    if column_name not in existing:
        cur.execute(f"ALTER TABLE companies ADD COLUMN {column_name} {column_type}")


def get_existing_urls(db_path: str = DB_PATH) -> set:
    """读取数据库已存在 URL，用于去重。"""
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("SELECT source_url FROM companies WHERE source_url IS NOT NULL AND source_url != ''")
    urls = {row[0] for row in cur.fetchall()}
    conn.close()
    return urls


def search_duckduckgo(keywords, max_results_per_kw: int = MAX_RESULTS_PER_KEYWORD):
    """DuckDuckGo 搜索并返回结构化结果。"""
    all_results = []
    with DDGS() as ddgs:
        for kw in keywords:
            try:
                items = list(
                    ddgs.text(
                        kw,
                        region="wt-wt",
                        safesearch="off",
                        max_results=max_results_per_kw,
                    )
                )
                log(f"关键词命中: {kw} -> {len(items)} 条")
            except Exception as e:
                log(f"[WARN] 搜索失败: {kw} | {e}")
                items = []

            for item in items:
                all_results.append(
                    {
                        "keyword": kw,
                        "title": (item.get("title") or "").strip(),
                        "snippet": (item.get("body") or "").strip(),
                        "url": (item.get("href") or "").strip(),
                    }
                )
    return all_results


def search_reddit(keywords, max_results_per_kw: int = 5):
    """
    使用 Reddit 公开 JSON 搜索（免费）。
    说明：不依赖 OAuth，但稳定性受 Reddit 反爬策略影响。
    """
    all_results = []
    for kw in keywords:
        url = (
            "https://www.reddit.com/search.json"
            f"?q={quote_plus(kw + ' agent security startup')}"
            f"&sort=new&t=month&limit={max_results_per_kw}"
        )
        try:
            req = Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AgentScout/1.0"
                },
            )
            with urlopen(req, timeout=20) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
            children = payload.get("data", {}).get("children", [])
            log(f"Reddit 命中: {kw} -> {len(children)} 条")
            for c in children:
                d = c.get("data", {})
                permalink = d.get("permalink", "")
                link = f"https://www.reddit.com{permalink}" if permalink else ""
                all_results.append(
                    {
                        "keyword": kw,
                        "title": (d.get("title") or "").strip(),
                        "snippet": (d.get("selftext") or "").strip()[:400],
                        "url": link.strip(),
                    }
                )
        except Exception as e:
            log(f"[WARN] Reddit 搜索失败: {kw} | {e}")
    return all_results


def search_arxiv(keywords, max_results_per_kw: int = 5):
    """
    使用 arXiv 官方 Atom API（免费且稳定）抓取论文线索。
    """
    all_results = []
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    for kw in keywords:
        query = quote_plus(f'all:"{kw}" AND all:"agent security"')
        url = (
            "http://export.arxiv.org/api/query"
            f"?search_query={query}&start=0&max_results={max_results_per_kw}"
            "&sortBy=submittedDate&sortOrder=descending"
        )
        try:
            req = Request(url, headers={"User-Agent": "AgentScout/1.0"})
            with urlopen(req, timeout=20) as resp:
                xml_text = resp.read().decode("utf-8", errors="ignore")
            root = ET.fromstring(xml_text)
            entries = root.findall("atom:entry", ns)
            log(f"arXiv 命中: {kw} -> {len(entries)} 条")
            for e in entries:
                title = (e.findtext("atom:title", default="", namespaces=ns) or "").strip()
                summary = (e.findtext("atom:summary", default="", namespaces=ns) or "").strip()
                link = ""
                for lk in e.findall("atom:link", ns):
                    href = lk.attrib.get("href", "")
                    if href and ("arxiv.org/abs/" in href or lk.attrib.get("rel") == "alternate"):
                        link = href
                        break
                all_results.append(
                    {
                        "keyword": kw,
                        "title": title,
                        "snippet": summary[:400],
                        "url": link.strip(),
                    }
                )
        except Exception as e:
            log(f"[WARN] arXiv 搜索失败: {kw} | {e}")
    return all_results


def filter_new_results(results, db_path: str = DB_PATH):
    """过滤空 URL、批次重复 URL、数据库已有 URL。"""
    existing_urls = get_existing_urls(db_path)
    seen = set()
    filtered = []
    for r in results:
        url = r.get("url", "").strip()
        if not url:
            continue
        if url in seen or url in existing_urls:
            continue
        seen.add(url)
        filtered.append(r)
    return filtered


PROMPT_TEMPLATE = """
你是资深科技投资研究员，任务是判断候选公司是否属于“Agent Security（智能体安全）”领域。

请基于以下信息分析：
标题：{title}
摘要：{snippet}
链接：{url}

判断标准（满足越多越可能属于 Agent Security）：
1) 面向 AI Agent / Autonomous Agent / LLM Agent 的安全防护；
2) 提供越狱防护、提示注入防护、行为监控、权限治理、红队测试、安全评估等能力；
3) 业务核心与“智能体安全”强相关，而非泛安全或泛 AI 工具。

请严格只返回 JSON（不要输出 markdown 代码块，不要额外解释），字段如下：
{{
  "is_agent_security": true/false,
  "name": "公司名（若无法判断可用 Unknown）",
  "tech_stack": "核心技术栈/能力简述",
  "team_score": 1-10（团队背景：创始人履历、安全/AI经验、过往创业成功）,
  "business_score": 1-10（业务数据：融资进展、客户牵引、商业化迹象）,
  "product_score": 1-10（产品能力：是否覆盖Agent核心安全能力）,
  "market_score": 1-10（市场空间与竞争格局）,
  "risk_score": 1-10（风险分，分越高风险越高）,
  "confidence": 1-10（基于公开信息完整度的置信度）,
  "score": 1-10（综合投资分，请基于上述维度加权得出）,
  "summary": "不超过120字中文总结",
  "evidence": [
    "证据1：来自标题/摘要/链接中的关键信息",
    "证据2：...",
    "证据3：..."
  ]
}}
""".strip()


def _extract_json_text(raw_text: str) -> str:
    """从模型返回中提取最可能的 JSON 文本。"""
    text = (raw_text or "").strip()
    code_block_match = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", text, re.IGNORECASE)
    if code_block_match:
        return code_block_match.group(1).strip()

    candidates = re.findall(r"\{[\s\S]*?\}", text)
    for c in candidates:
        if "is_agent_security" in c:
            return c.strip()

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1].strip()

    return text


def analyze_candidate_with_deepseek(item: dict, client: OpenAI):
    """调用 DeepSeek 分析单条候选。"""
    prompt = PROMPT_TEMPLATE.format(
        title=item.get("title", ""),
        snippet=item.get("snippet", ""),
        url=item.get("url", ""),
    )
    try:
        resp = client.chat.completions.create(
            model=MODEL_NAME,
            temperature=0.2,
            messages=[
                {"role": "system", "content": "你是严谨的投资分析助手，只输出合法 JSON。"},
                {"role": "user", "content": prompt},
            ],
        )
        content = resp.choices[0].message.content if resp.choices else ""
        data = json.loads(_extract_json_text(content))

        is_agent_security = bool(data.get("is_agent_security", False))
        name = str(data.get("name", "Unknown")).strip() or "Unknown"
        tech_stack = str(data.get("tech_stack", "")).strip()
        summary = str(data.get("summary", "")).strip()
        evidence_raw = data.get("evidence", [])
        if isinstance(evidence_raw, list):
            evidence = [str(x).strip() for x in evidence_raw if str(x).strip()]
        else:
            evidence = [str(evidence_raw).strip()] if str(evidence_raw).strip() else []

        def norm_score(v, default=1):
            try:
                vv = int(v)
            except Exception:
                vv = default
            return max(1, min(10, vv))

        team_score = norm_score(data.get("team_score", 5), default=5)
        business_score = norm_score(data.get("business_score", 5), default=5)
        product_score = norm_score(data.get("product_score", 5), default=5)
        market_score = norm_score(data.get("market_score", 5), default=5)
        risk_score = norm_score(data.get("risk_score", 5), default=5)
        confidence = norm_score(data.get("confidence", 5), default=5)

        # 若模型综合分不可靠，使用可解释维度加权兜底
        weighted = (
            team_score * 0.25
            + business_score * 0.25
            + product_score * 0.20
            + market_score * 0.20
            + (11 - risk_score) * 0.10
        )
        try:
            score = int(data.get("score", 1))
        except Exception:
            score = round(weighted)
        score = max(1, min(10, score))

        return {
            "is_agent_security": is_agent_security,
            "name": name,
            "tech_stack": tech_stack,
            "score": score,
            "summary": summary,
            "team_score": team_score,
            "business_score": business_score,
            "product_score": product_score,
            "market_score": market_score,
            "risk_score": risk_score,
            "confidence": confidence,
            "evidence": json.dumps(evidence, ensure_ascii=False),
            "source_url": item.get("url", ""),
        }
    except Exception as e:
        log(f"[WARN] DeepSeek 解析失败: {item.get('url', '')} | {e}")
        return None


def upsert_company(record: dict, db_path: str = DB_PATH) -> None:
    """仅当命中赛道时写入数据库。"""
    if not record or not record.get("is_agent_security"):
        return

    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT OR IGNORE INTO companies (
            name, tech_stack, score, summary, source_url, found_date,
            team_score, business_score, product_score, market_score, risk_score, confidence, evidence
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            record.get("name", "Unknown"),
            record.get("tech_stack", ""),
            int(record.get("score", 1)),
            record.get("summary", ""),
            record.get("source_url", ""),
            datetime.now().strftime("%Y-%m-%d"),
            int(record.get("team_score", 5)),
            int(record.get("business_score", 5)),
            int(record.get("product_score", 5)),
            int(record.get("market_score", 5)),
            int(record.get("risk_score", 5)),
            int(record.get("confidence", 5)),
            record.get("evidence", "[]"),
        ),
    )
    conn.commit()
    conn.close()


def show_top5(db_path: str = DB_PATH) -> None:
    """控制台打印 Top5。"""
    conn = sqlite3.connect(db_path)
    query = """
    SELECT name, tech_stack, score, summary, source_url, found_date
    FROM companies
    ORDER BY score DESC, id DESC
    LIMIT 5
    """
    df = pd.read_sql_query(query, conn)
    conn.close()

    if df.empty:
        log("数据库暂无可展示数据。")
    else:
        log("当前数据库评分最高 Top 5：")
        print(df.to_string(index=False))


def run_scan_pipeline() -> None:
    """主流程：搜索 -> 去重 -> AI 分析 -> 入库 -> 打印 Top5。"""
    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        raise ValueError(
            "未检测到 DEEPSEEK_API_KEY。请先在系统环境变量中配置，再运行脚本。"
        )

    client = OpenAI(api_key=api_key, base_url="https://api.deepseek.com")
    init_db()

    log("开始执行 Agent Security 扫描流程...")
    # 多源免费采集：DuckDuckGo + Reddit + arXiv
    ddg_results = search_duckduckgo(SEARCH_KEYWORDS, max_results_per_kw=MAX_RESULTS_PER_KEYWORD)
    reddit_results = search_reddit(SEARCH_KEYWORDS, max_results_per_kw=3)
    arxiv_results = search_arxiv(SEARCH_KEYWORDS, max_results_per_kw=3)
    raw_results = ddg_results + reddit_results + arxiv_results
    log(
        "搜索结果总数："
        f"{len(raw_results)}（DDG={len(ddg_results)}, Reddit={len(reddit_results)}, arXiv={len(arxiv_results)}）"
    )

    candidates = filter_new_results(raw_results)
    log(f"待分析候选数（去重后）：{len(candidates)}")
    if len(candidates) > MAX_CANDIDATES_PER_RUN:
        log(
            f"为降低负载，本轮仅分析前 {MAX_CANDIDATES_PER_RUN} 条候选（可通过 SCOUT_MAX_CANDIDATES_PER_RUN 调整）。"
        )
        candidates = candidates[:MAX_CANDIDATES_PER_RUN]

    saved_count = 0
    fail_count = 0
    for idx, item in enumerate(candidates, start=1):
        log(f"[{idx}/{len(candidates)}] 分析中：{item.get('title', '')[:80]}")
        try:
            record = analyze_candidate_with_deepseek(item, client)
            if record and record.get("is_agent_security"):
                upsert_company(record)
                saved_count += 1
        except Exception as e:
            fail_count += 1
            log(f"[WARN] 第 {idx} 条处理失败：{e}")

    log(f"扫描完成，新增入库（尝试）数量：{saved_count}，失败数量：{fail_count}")
    show_top5()


if __name__ == "__main__":
    try:
        run_scan_pipeline()
    except Exception as e:
        log(f"[FATAL] 本轮执行失败: {e}")
        log(traceback.format_exc())
        raise
