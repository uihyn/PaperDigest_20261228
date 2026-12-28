"""안내 문서: 링크가 가리키는 파일과 제목이 있는지, 눌러서 표시하는 체크리스트가 README.md 와 같은지.

README.md 의 3단계부터를 고쳤으면 체크리스트(.github/ISSUE_TEMPLATE/setup.md)를 다시 만든다:

  python3 tests/test_docs.py --write
"""

import posixpath
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUIDE, MANUAL, CHECKLIST = "README.md", "docs/사용법.md", ".github/ISSUE_TEMPLATE/setup.md"
# 프로그램·설정에서 안내 문서를 부르는 곳 ("README.md 3단계", "사용법.md 의 '초인종 달기'")
CALLERS = ("관심사.md", "tests/fixtures/관심사-빈칸.md", "config.toml", ".claude/CLAUDE.md", "paperdigest/interests.py",
           "tools/gmail-doorbell.gs", GUIDE)
REPO = "/주인/저장소"            # GitHub 에서 문서를 연 주소는 <저장소>/blob/main/<문서>
SCREENS = r"(settings/secrets/actions(/new)?|actions/workflows/paper-digest\.yml|issues/new\?template=setup\.md)$"

FRONT = """---
name: 설정 체크리스트
about: 저장소 첫 화면의 3단계부터, 칸을 눌러 표시하며 설정하기
title: 논문 메일 설정
---

네모 칸을 누르면 표시됩니다. [저장소 첫 화면](../blob/main/README.md)의 3단계부터와 같은 내용입니다. 질문이 나오면 내게 맞는 답(👉)만 펼치세요. 다 하면 맨 아래 **Close issue** 로 닫습니다.

"""


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def checklist() -> str:
    """README.md 의 3단계부터를 이슈 양식으로. 이슈 화면(…/issues/1)에서도 링크가 내 저장소로 이어지게 고친다."""
    text = read(GUIDE)
    steps = text[text.index("## 3단계."):text.index("## 이 저장소에 든 것")].replace("](../../", "](../")
    steps = steps.replace("](#", f"]({GUIDE}#")
    return FRONT + re.sub(r"\]\((?!\.\./|https?:)", "](../blob/main/", steps)


def without_code(text: str) -> str:
    return re.sub(r"^ *```.*?^ *```$", "", text, flags=re.S | re.M)


def links(text: str) -> list[str]:
    return re.findall(r"\]\(([^)\s]+)\)", without_code(text))


def anchors(name: str) -> set[str]:
    """GitHub 가 제목에 붙이는 이름: 소문자로, 문장 부호는 빼고, 빈칸은 하이픈으로."""
    heads = re.findall(r"^#+ (.+)$", without_code(read(name)), re.M)
    return {re.sub(r"[^\w\- ]", "", h.strip().lower()).replace(" ", "-") for h in heads}


class LinkTest(unittest.TestCase):
    def follow(self, page: str, link: str) -> None:
        """page(저장소 안의 주소)를 열고 link 를 누르면 있는 파일·제목이나 내 저장소의 화면이 나와야 한다."""
        path, _, anchor = link.partition("#")
        there = posixpath.normpath(posixpath.join(REPO, posixpath.dirname(page), path)) if path else posixpath.join(REPO, page)
        self.assertTrue(there.startswith(REPO + "/"), f"저장소 밖으로 나가는 링크: {there}")
        there = there.removeprefix(REPO + "/")
        if (found := re.match(r"(?:blob|edit)/main/(.+)", there)) is None:
            self.assertRegex(there, SCREENS)
            return
        self.assertTrue((ROOT / found.group(1)).is_file(), there)
        if anchor:
            self.assertIn(anchor, anchors(found.group(1)))

    def test_documents(self):
        for name in (GUIDE, MANUAL):
            for link in links(read(name)):
                if not link.startswith("https://"):
                    with self.subTest(doc=name, link=link):
                        self.follow(f"blob/main/{name}", link)

    def test_checklist(self):
        found = links(checklist())
        self.assertIn("../settings/secrets/actions/new", found)
        self.assertIn("../edit/main/관심사.md", found)
        for link in found:
            if not link.startswith("https://"):
                with self.subTest(link=link):
                    self.follow("issues/1", link)

    def test_names_called_from_program(self):
        """사용자가 보는 글에서 부르는 단계와 제목이 안내 문서에 정말 있는지."""
        guide, manual = without_code(read(GUIDE)), without_code(read(MANUAL))
        for name in CALLERS:
            text = read(name)
            for n in re.findall(r"README\.md`? (\d+)단계", text):
                with self.subTest(file=name, step=n):
                    self.assertRegex(guide, rf"(?m)^## {n}단계\. ")
            for title in re.findall(r"사용법\.md 의 ['\"]([^'\"]+)['\"]", text):
                with self.subTest(file=name, title=title):
                    self.assertRegex(manual, rf"(?m)^#+ {re.escape(title)}")


class GuideTest(unittest.TestCase):
    def test_checklist_is_up_to_date(self):
        self.assertTrue(read(CHECKLIST) == checklist(), "README.md 와 체크리스트가 다릅니다: python3 tests/test_docs.py --write")

    def test_only_one_document_to_read_first(self):
        """저장소에 들어오면 무엇부터 읽을지 헷갈리지 않게, 최상위에는 안내 문서를 README.md 하나만 둔다."""
        self.assertEqual({p.name for p in ROOT.glob("*.md")} - {"관심사.md", "학술지-IF.md"}, {GUIDE})

    def test_every_fold_is_closed(self):
        for name in (GUIDE, MANUAL):
            text = without_code(read(name))
            self.assertEqual(text.count("<details>"), text.count("</details>"), name)


if __name__ == "__main__":
    if "--write" in sys.argv:
        (ROOT / CHECKLIST).write_text(checklist(), encoding="utf-8")
        print(f"{CHECKLIST} 를 다시 만들었습니다")
    else:
        unittest.main()
