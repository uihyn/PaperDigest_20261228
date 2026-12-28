"""메일 미리보기: 시험용 논문으로 매일(요약 있는 날·없는 날)·주간 메일과 메일 창구 답장 HTML 을 preview/ 에 만든다.

  python3 tests/preview.py

preview/example.html 은 가상의 논문 한 편으로 만든 메일로, README 의 그림(.github/메일-예시.png)은 이것을 찍은 것이다.
"""

import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from helpers import INTERESTS, ROOT, FakeSearcher, sample_config, sample_interests, sample_papers  # noqa: E402

from paperdigest import impact, interests, lookup, mailcmd, periods, render, review  # noqa: E402
from paperdigest.edit import InterestsDoc  # noqa: E402
from paperdigest.inbox import Outcome  # noqa: E402
from paperdigest.match import Matcher  # noqa: E402
from paperdigest.models import Author, Impact, Paper  # noqa: E402


def example() -> render.Mail:
    """README 그림: 논문·저자·학술지·결과가 모두 가상인 일일 메일."""
    profile = interests.parse("## 키워드\n- mitophagy, 미토파지\n- PINK1, Parkin\n## 주목 저자\n- Gildong Hong\n").profiles[0]
    p = Paper(key="MED:1", title="[예시] PINK1 activity sets the pace of mitophagy in human neurons",
              journal="Example J Cell Biol", pub_date="2026-12-17", impact=Impact("7.4", 2025),
              authors=[Author("Seong", "CH", places=[0]), Author("Lee", "MR", places=[0]), Author("Hong", "GD", "Gildong", places=[1])],
              affiliations=["Namwon University, South Korea", "Hwalbin Institute of Biology, South Korea"])
    p.themes[""] = Matcher(profile).evaluate(p)
    result = {"score": 9, "reason": "PINK1 활성과 미토파지 속도를 직접 잰 연구", "summary": {
        "basis": "full_text",
        "conclusions": ["PINK1 활성이 손상된 미토콘드리아를 없애는 속도를 정한다."],
        "results": ["사람 신경세포에서 PINK1 활성을 절반으로 낮추자 미토파지가 두 배 넘게 느려졌다.",
                    "Parkin 을 늘려도 느려진 속도는 돌아오지 않았다.", "PINK1 을 다시 넣자 하루 안에 회복되었다."],
        "relevance": ["내 연구 주장 1(PINK1 활성이 먼저 필요함)을 뒷받침한다."]}}
    return render.daily([p], profile, sample_config(), dt.date(2026, 12, 18), "12월 21일 (월) 주간 주목 논문",
                        reviews={p.key: result})


def main() -> None:
    out = ROOT / "preview"
    out.mkdir(exist_ok=True)
    cfg, ints = sample_config(), sample_interests()
    profile = ints.profiles[0]
    m = Matcher(profile)
    papers = []
    for p in sample_papers():
        tm = m.evaluate(p)
        if tm:
            p.themes[""] = tm
            p.day = "2026-12-15"
            papers.append(p)
    journals = impact.Journals(ROOT, {}, dt.date(2026, 12, 16))
    journals.label(papers)
    daily = render.daily(papers, profile, cfg, dt.date(2026, 12, 16), "12월 21일 (월) 주간 주목 논문")
    (out / "daily.html").write_text(daily.html, encoding="utf-8")

    period = periods.parse_id("weekly-2026-12-21")
    sec = {"theme": "", "scores": {
        "MED:41500001": {"score": 9, "reason": "PRG-1 표적 인식 규칙을 직접 다룬 연구로 내 주장 1과 바로 맞닿음"},
        "PPR:PPR1100001": {"score": 6, "reason": "선충 Argonaute 의 바이러스 방어 역할, 생식세포 소형 RNA 와는 거리가 있음"}},
        "summaries": {
            "MED:41500001": {
                "basis": "full_text",
                "conclusions": ["PRG-1 은 씨앗 부위의 불일치를 상당히 허용해, piRNA 가 생식세포 전사체 대부분을 감시할 수 있다.",
                                "piRNA 표적화 뒤 22G-RNA 증폭에는 MUT-16 이 꼭 필요하다."],
                "results": ["씨앗 2~7번 위치에 불일치가 하나 있어도 표적 침묵이 유지되었다.",
                            "보조 부위(14~19번) 쌍이 씨앗 불일치를 보완했다.",
                            "mut-16 돌연변이에서는 piRNA 표적에 22G-RNA 가 생기지 않았다.",
                            "CSR-1 표적 유전자는 piRNA 표적 부위가 있어도 침묵되지 않았다.",
                            "21U-RNA 양을 낮추면 표적 침묵이 세대가 지나며 서서히 풀렸다."],
                "relevance": ["내 주장 1(불완전 염기쌍으로 대부분의 전사체 감시)을 직접 뒷받침한다.",
                              "CSR-1 보호 결과는 주장 2(자기 전사체 허가)와도 이어진다."]},
            "PPR:PPR1100001": {
                "basis": "abstract",
                "conclusions": ["Orsay 바이러스 감염 때 여러 Argonaute 의 위치와 양이 바뀐다."],
                "results": ["감염 뒤 몇몇 Argonaute 가 세포 안 위치를 옮겼다.",
                            "RDE-1 과 함께 다른 WAGO 들도 감염 경과에 영향을 주었다.",
                            "Argonaute 결손 조합에 따라 바이러스 양이 달랐다."],
                "relevance": ["바이러스 방어 경로의 Argonaute 동역학으로, 생식세포 WAGO 경로와 비교해 볼 만하다."]}},
        "topics": [{"name": "piRNA 표적 인식 규칙", "summary": "씨앗 불일치 허용과 22G-RNA 증폭 조건이 밝혀졌다.",
                    "papers": ["MED:41500001"]},
                   {"name": "선충 Argonaute 의 항바이러스 역할", "summary": "감염 중 Argonaute 동역학을 추적했다.",
                    "papers": ["PPR:PPR1100001"]}]}
    sec_obj = review.Section(period, profile, papers)
    picks = review.choose(sec_obj, review.scores_of(sec), cfg.weekly, cfg.must_read_score)
    weekly = render.periodic(period, profile, cfg, papers, sec, picks)
    (out / "weekly.html").write_text(weekly.html, encoding="utf-8")
    fallback = render.periodic(period, profile, cfg, papers, None, [])
    (out / "weekly-fallback.html").write_text(fallback.html, encoding="utf-8")

    # 매일 메일, Claude 요약이 온 날 (주간과 같은 점수·요약을 그대로 씀)
    reviews = {k: {"score": v["score"], "reason": v["reason"], "summary": sec["summaries"].get(k)}
               for k, v in sec["scores"].items()}
    daily_review = render.daily(papers, profile, cfg, dt.date(2026, 12, 16), "12월 21일 (월) 주간 주목 논문",
                                reviews=reviews)
    (out / "daily-review.html").write_text(daily_review.html, encoding="utf-8")

    # 메일 창구 답장: 키워드·저자 더하기 + 찾기
    now = dt.datetime(2026, 12, 16, 10, 47, tzinfo=dt.timezone(dt.timedelta(hours=9)))
    req = mailcmd.parse_request("관심사 추가하고 찾아 줘", "키워드: CSR-2, PRG-1 (함께: elegans)\n저자: Alla Grishok\n"
                                                         "찾기: piRNAs survey germline transcripts through imperfect "
                                                         "pairing\n기간: 2주")
    doc = InterestsDoc(INTERESTS.read_text(encoding="utf-8"))
    edit = None
    for c in req.adds:
        edit = doc.add(c.section, c.values, None, edit)
    def search(query, limit=300):     # 시험용 논문 가운데 문장의 낱말이 하나라도 있는 것 (Europe PMC 의 OR 검색처럼)
        words = lookup.content_words(req.searches[0].values[0])
        recs = [r for r in FakeSearcher().records
                if any(w in (r.get("title", "") + " " + r.get("abstractText", "")).lower() for w in words)]
        return recs, len(recs)
    found = [lookup.find(c.values, req.period_days, profile, now.date(), searcher=search) for c in req.searches]
    for f in found:
        journals.label(f.papers)
    answer = render.reply("관심사 추가하고 찾아 줘", Outcome(req, edit=edit, saved=True, found=found), cfg, now,
                          "https://github.com/OWNER/paper-digest")
    (out / "reply.html").write_text(answer.html, encoding="utf-8")
    help_req = mailcmd.parse_request("안녕하세요", "잘 받고 있어요")
    helped = render.reply("안녕하세요", Outcome(help_req, help=True), cfg, now)
    (out / "reply-help.html").write_text(helped.html, encoding="utf-8")
    shown = example()
    (out / "example.html").write_text(shown.html, encoding="utf-8")
    for mail in (daily, daily_review, weekly, fallback, answer, helped, shown):
        print(mail.subject)
    print(f"→ {out}/daily.html, daily-review.html, weekly.html, weekly-fallback.html, reply.html, reply-help.html, example.html")


if __name__ == "__main__":
    main()
