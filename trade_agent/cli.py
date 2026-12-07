"""Command-line interface for Trade Lead Agent."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Sequence

from .config import AppConfig
from .db import Database
from .pipeline import TradePipeline
from .web_ui import create_server


def _cmd_init(base_dir: Path) -> int:
    env_dst = base_dir / ".env"
    env_src = base_dir / ".env.example"
    if not env_dst.exists() and env_src.exists():
        shutil.copyfile(env_src, env_dst)
        print(f"Created {env_dst}")
    else:
        print(f"Exists: {env_dst}")

    prof_dst = base_dir / "profile.json"
    prof_src = base_dir / "profile.example.json"
    if not prof_dst.exists() and prof_src.exists():
        shutil.copyfile(prof_src, prof_dst)
        print(f"Created {prof_dst}")
    else:
        print(f"Exists: {prof_dst}")

    cfg = AppConfig.load(base_dir=base_dir)
    Database(cfg.db_path)
    print(f"Database ready: {cfg.db_path}")
    print("Next: edit .env and profile.json, then run `python main.py web` or `python main.py discover ...`.")
    return 0


def _cmd_review(pipeline: TradePipeline) -> int:
    drafts = pipeline.db.list_drafts(status="pending_review", limit=50)
    if not drafts:
        print("没有待审核的邮件草稿。")
        return 0

    print(f"共有 {len(drafts)} 封待人工确认草稿：\n")
    for d in drafts:
        print("=" * 72)
        print(
            f"草稿 #{d['id']} | 客户: {d['lead_name']} | "
            f"类型: {d.get('lead_business_type') or '-'} | 匹配分: {d.get('lead_match_score')}"
        )
        print(f"官网: {d.get('lead_website') or '-'}")
        print(f"AI 理由: {d.get('lead_match_reason') or '-'}")
        print(f"收件人: {d['to_email'] or '(未找到，请手动输入)'}")
        print(f"主题: {d['subject']}")
        print("-" * 72)
        print(d["body"])
        print("-" * 72)

        while True:
            choice = input(
                "[s]确认发送  [g]写入Gmail草稿箱  [e]修改收件人/主题  [x]丢弃  [n]跳过  [q]退出 > "
            ).strip().lower()
            if choice == "q":
                return 0
            if choice == "n":
                break
            if choice == "x":
                pipeline.db.update_draft(int(d["id"]), status="discarded")
                print(f"已丢弃草稿 #{d['id']}")
                break
            if choice == "e":
                new_to = input(f"新收件人 (回车保持 {d['to_email']}): ").strip()
                new_sub = input(f"新主题 (回车保持原主题): ").strip()
                pipeline.db.update_draft(
                    int(d["id"]),
                    to_email=new_to or None,
                    subject=new_sub or None,
                )
                d = pipeline.db.get_draft(int(d["id"])) or d
                print("已更新。")
                continue
            if choice == "g":
                try:
                    res = pipeline.sync_draft_to_gmail(int(d["id"]))
                    print(f"已同步到 Gmail 草稿箱 (Message-ID: {res['message_id']})")
                except Exception as exc:
                    print(f"同步失败: {exc}")
                continue
            if choice == "s":
                if not d["to_email"]:
                    print("收件人为空，请先按 [e] 填写邮箱。")
                    continue
                confirm = input(f"确认发送到 {d['to_email']}? (yes/no): ").strip().lower()
                if confirm not in ("y", "yes"):
                    continue
                try:
                    res = pipeline.send_confirmed_draft(int(d["id"]))
                    print(f"发送成功！Message-ID: {res['message_id']}")
                    break
                except Exception as exc:
                    print(f"发送失败: {exc}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="trade-lead-agent",
        description="轻量化外贸 B2B 获客 Agent (Google Maps + 官网分析 + AI + Gmail)",
    )
    parser.add_argument("--dir", default=".", help="项目根目录（包含 .env 和 profile.json）")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="初始化 .env、profile.json 与 SQLite 数据库")

    p_disc = sub.add_parser("discover", help="通过 Serper Google Maps 搜索潜在客户")
    p_disc.add_argument("query", help="搜索关键词，如 'LED lighting distributor'")
    p_disc.add_argument("--location", default="", help="目标国家或城市，如 'Germany'")
    p_disc.add_argument("--gl", default="", help="国家代码，如 de, us, gb")
    p_disc.add_argument("--hl", default="en", help="语言代码，默认 en")
    p_disc.add_argument("--pages", type=int, default=1, help="搜索页数，默认 1")

    p_imp = sub.add_parser("import-json", help="从本地 JSON 文件导入 Google Maps 列表")
    p_imp.add_argument("json_file", help="包含 places 列表的 JSON 文件路径")
    p_imp.add_argument("--country", default="", help="标记国家/地区")

    p_enr = sub.add_parser("enrich", help="抓取官网、找邮箱、AI 评估打分并生成开发信草稿")
    p_enr.add_argument("--limit", type=int, default=20, help="本次处理条数")
    p_enr.add_argument("--force", action="store_true", help="强制重新抓站和 AI 分析")
    p_enr.add_argument("--sync-gmail", action="store_true", help="自动同步高分草稿到 Gmail 草稿箱")

    p_list = sub.add_parser("list", help="查看潜在客户列表")
    p_list.add_argument("--stage", default=None, help="按阶段筛选")
    p_list.add_argument("--min-score", type=int, default=None, help="最低匹配分")
    p_list.add_argument("--limit", type=int, default=30, help="显示条数")

    sub.add_parser("review", help="在终端逐封审核草稿并人工确认发送")

    p_rep = sub.add_parser("sync-replies", help="通过 Gmail IMAP 追踪客户回复")
    p_rep.add_argument("--days", type=int, default=14, help="回溯检查天数")

    p_fu = sub.add_parser("followups", help="为到期未回复客户生成跟进邮件草稿")
    p_fu.add_argument("--limit", type=int, default=20, help="本次生成条数")
    p_fu.add_argument("--sync-gmail", action="store_true", help="自动同步到 Gmail 草稿箱")

    p_web = sub.add_parser("web", help="启动本地 Web 审核台")
    p_web.add_argument("--host", default="127.0.0.1", help="监听地址")
    p_web.add_argument("--port", type=int, default=8765, help="监听端口")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    base_dir = Path(args.dir).resolve()

    if args.command == "init":
        return _cmd_init(base_dir)

    config = AppConfig.load(base_dir=base_dir)
    pipeline = TradePipeline(config=config)

    if args.command == "discover":
        res = pipeline.discover(
            args.query, location=args.location, gl=args.gl, hl=args.hl, pages=args.pages
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command == "import-json":
        raw = json.loads(Path(args.json_file).read_text(encoding="utf-8"))
        places = raw.get("places", raw) if isinstance(raw, dict) else raw
        res = pipeline.import_places_json(places, country=args.country)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command == "enrich":
        res = pipeline.enrich(
            limit=args.limit,
            force=args.force,
            sync_gmail_drafts=args.sync_gmail,
            progress_cb=print,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command == "list":
        leads = pipeline.db.list_leads(
            stage=args.stage, min_score=args.min_score, limit=args.limit
        )
        for l in leads:
            print(
                f"#{l['id']:>3} | score={str(l['match_score'] or '-'):>3} | "
                f"{l['stage']:<12} | {l['business_type'] or '-':<14} | "
                f"{l['selected_email'] or '(no email)':<28} | {l['name']}"
            )
        return 0

    if args.command == "review":
        return _cmd_review(pipeline)

    if args.command == "sync-replies":
        res = pipeline.sync_replies(days=args.days)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command == "followups":
        res = pipeline.prepare_followups(limit=args.limit, sync_gmail_drafts=args.sync_gmail)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command == "web":
        server = create_server(pipeline, host=args.host, port=args.port)
        print(f"Trade Lead Agent Web 审核台已启动: http://{args.host}:{args.port}")
        print("按 Ctrl+C 停止服务。")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\n已停止服务。")
        finally:
            server.server_close()
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
