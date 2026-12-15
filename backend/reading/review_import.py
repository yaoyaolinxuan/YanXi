"""从 OpenReview 公开讨论归档补录已导入正文的论文，不联网、不调用模型。"""

import argparse
import json
from pathlib import Path

from backend.library import init_catalog, paper_store
from . import review_fetch, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paper_id")
    parser.add_argument("thread", type=Path, help="含 note 和 replies 的单篇 JSON 文件")
    parser.add_argument("--db", type=Path, default=init_catalog.DB)
    args = parser.parse_args()
    db = args.db.resolve()
    if not db.is_file() or args.paper_id not in paper_store.available_paper_ids(db):
        parser.error("在指定工作台中未找到这篇论文的正文。")
    summary.ROOT = db.with_name(db.name + ".reading")
    paper = init_catalog.get_paper(db, args.paper_id)
    try:
        thread = json.loads(args.thread.read_text(encoding="utf-8"))
        if not isinstance(thread, dict):
            parser.error("请提供单篇讨论的 JSON 对象。")
        count = review_fetch.import_thread(paper, thread)
    except (OSError, ValueError, review_fetch.ReviewUnavailable) as exc:
        parser.error(str(exc))
    print(f"{paper['short_name']} 已收录 {count} 份正式审稿。")


if __name__ == "__main__":
    main()
