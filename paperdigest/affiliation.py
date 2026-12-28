"""저자 소속 다루기: 긴 주소에서 메일 주소를 지우고(clean), 메일에 보일 '기관, 나라'로 줄여(short) 번호를 매긴다(numbered).

PubMed·Crossref 의 소속은 정해진 모양이 없는 글이다:
  Department of Biology, McGill University; Montreal, H3A 1B1, Canada.
  Biology of Non-coding RNA group, Institute of Molecular Biology, Mainz, Germany. someone@example.org.
쉼표로 나눈 조각 가운데 대학을 먼저, 없으면 연구소·병원·회사를 고르고 나라를 붙인다:
  McGill University, Canada / Institute of Molecular Biology, Germany
"""

from __future__ import annotations

import html
import re
from typing import Iterable

from .models import Paper

MAX_NAME = 90            # 기관 이름이 이보다 길면 줄인다
MAX_PAIR = 90            # '연구소, 학술원' 을 함께 보일 때의 길이
MAX_PLACES = 6           # 논문 하나에 보일 소속 수

# --------------------------------------------------------------------------- 나라

_COUNTRIES = """
USA: United States of America, United States, USA, U.S.A, U.S, US, New Mexico
UK: United Kingdom, UK, U.K, Great Britain, England, Scotland, Wales, Northern Ireland
China: People's Republic of China, People’s Republic of China, P.R. China, P. R. China, PR China, P.R.China, China, PRC, Inner Mongolia
South Korea: Republic of Korea, South Korea, Korea
Taiwan: Taiwan
Hong Kong: Hong Kong
Macau: Macau, Macao
Netherlands: The Netherlands, Netherlands
Czechia: Czech Republic, Czechia
Russia: Russian Federation, Russia
Türkiye: Türkiye, Turkiye, Turkey
Iran: Islamic Republic of Iran, Iran
Vietnam: Viet Nam, Vietnam
UAE: United Arab Emirates, UAE
Germany: Germany, Deutschland
Spain: Spain, España
Italy: Italy, Italia
Brazil: Brazil, Brasil
Mexico: Mexico, México
Belgium: Belgium
Switzerland: Switzerland
Slovakia: Slovak Republic, Slovakia
North Macedonia: North Macedonia, Macedonia
Côte d'Ivoire: Côte d'Ivoire, Ivory Coast
Democratic Republic of the Congo: Democratic Republic of the Congo, Democratic Republic of Congo
""".strip()
_SAME_NAME = """Afghanistan Albania Algeria Angola Argentina Armenia Australia Austria Azerbaijan Bahrain Bangladesh
Belarus Benin Bolivia Botswana Bulgaria Burundi Cambodia Cameroon Canada Chile Colombia Croatia Cuba Cyprus Denmark
Ecuador Egypt Eritrea Estonia Ethiopia Finland France Gabon Gambia Ghana Greece Greenland Guatemala Guinea Honduras
Hungary Iceland India Indonesia Iraq Ireland Israel Jamaica Japan Jordan Kazakhstan Kenya Kuwait Kyrgyzstan Laos
Latvia Lebanon Libya Lithuania Luxembourg Madagascar Malawi Malaysia Mali Malta Mauritius Moldova Monaco Mongolia
Montenegro Morocco Mozambique Myanmar Namibia Nepal Nicaragua Niger Nigeria Norway Oman Pakistan Palestine Panama
Paraguay Peru Philippines Poland Portugal Qatar Romania Rwanda Senegal Serbia Singapore Slovenia Somalia Sudan Sweden
Syria Tajikistan Tanzania Thailand Togo Tunisia Uganda Ukraine Uruguay Uzbekistan Venezuela Yemen Zambia Zimbabwe"""
_TWO_WORDS = ["Bosnia and Herzegovina", "Burkina Faso", "Costa Rica", "Dominican Republic", "El Salvador", "New Zealand",
              "Papua New Guinea", "Puerto Rico", "Saudi Arabia", "Sierra Leone", "South Africa", "Sri Lanka"]

COUNTRY: dict[str, str] = {n: n for n in _SAME_NAME.split() + _TWO_WORDS}
for _line in _COUNTRIES.splitlines():
    _name, _, _forms = _line.partition(":")
    COUNTRY.update({f.strip(): _name for f in _forms.split(",")})
_COUNTRY_NAMES = set(COUNTRY.values())
_COUNTRY = re.compile(r"(?<!\w)(" + "|".join(map(re.escape, sorted(COUNTRY, key=len, reverse=True))) + r")(?!\w)")

# 나라 없이 주(州)만 적은 미국 주소. Georgia 는 나라 이름이기도 하지만 논문에서는 대개 미국의 주다
_STATES = """Alabama Alaska Arizona Arkansas California Colorado Connecticut Delaware Florida Georgia Hawaii Idaho
Illinois Indiana Iowa Kansas Kentucky Louisiana Maine Maryland Massachusetts Michigan Minnesota Mississippi Missouri
Montana Nebraska Nevada Ohio Oklahoma Oregon Pennsylvania Tennessee Texas Utah Vermont Virginia Washington Wisconsin
Wyoming""".split() + [
    "New Hampshire", "New Jersey", "New Mexico", "New York", "North Carolina", "North Dakota", "Rhode Island",
    "South Carolina", "South Dakota", "West Virginia"]
_CODES = ("AL AK AZ AR CA CO CT DC DE FL GA HI IA ID IL IN KS KY LA MA MD ME MI MN MO MS MT NC ND NE NH NJ NM NV NY OH "
          "OK OR PA RI SC SD TN TX UT VA VT WA WI WV WY").split()
_PROVINCES = set("""Anhui Beijing Chongqing Fujian Gansu Guangdong Guangxi Guizhou Hainan Hebei Heilongjiang Henan
Hubei Hunan Jiangsu Jiangxi Jilin Liaoning Ningxia Qinghai Shaanxi Shandong Shanghai Shanxi Sichuan Tianjin Tibet
Xinjiang Yunnan Zhejiang Alberta Manitoba Ontario Quebec Québec Queensland Tasmania Victoria AB BC MB NB NS ON QC ACT
NSW QLD VIC""".split()) | {
    "Inner Mongolia", "British Columbia", "Nova Scotia", "New South Wales", "Australian Capital Territory"}
_STATE = re.compile(r"^(?:" + "|".join(_STATES) + "|" + "|".join(_CODES) + r")\.?(?:\s+\d{5}(?:-\d{4})?)?$|"
                    r"\b(?:" + "|".join(_CODES) + r")\s+\d{5}(?:-\d{4})?$")

# --------------------------------------------------------------------------- 기관

_UNIVERSITY = re.compile(
    r"\bUniv(?:\b|ersit(?:y|ies|é|à|ät|at|as|a|et|eit)\b|ersidad\w*\b|erzit\w*|ersiti\b)|\bÜniversite|\bUniwersytet|"
    r"\bHochschule\b|\bPolytechni|\bPolit[eéè]cni|\bInstitutes? of (?:Science and )?Technology\b|"
    r"\b(?:ETH|EPFL|MIT|Caltech|Technion|Weizmann|Sorbonne|KAIST|POSTECH|[DG]?GIST|UNIST|UCLouvain)\b|"
    r"\bKarolinska Institut|\bKU Leuven\b|\bUMass Chan\b|\bUT Southwestern\b|\b(?:LMU|TU|RWTH) [A-Z]|"
    r"\b(?:Imperial|King['’]s|Trinity|Dartmouth|Baylor|Albert Einstein|Birkbeck) College\b|"
    r"\b(?:Harvard|Yale|Stanford|NYU|Johns Hopkins|Icahn|Mount Sinai|Weill|Geisel|Duke-NUS)\b.*"
    r"\b(?:School|Medicine|College)\b|\b[ÉE]cole (?:Normale|Polytechnique)", re.IGNORECASE)
_STREET = re.compile(r"^\d+[\w-]*\s.*|\bUniversity (?:Road|Avenue|Ave|Street|St|Place|Park|Drive|Blvd|Boulevard|Way)\b",
                     re.IGNORECASE)
_UNIVERSITY_PLACE = re.compile(      # 대학 병원: 대학이 따로 있으면 대학을
    r"\bHospital|\bH[oô]pital|\bKlinik|\bClinic|\bInfirmary\b", re.IGNORECASE)
_CAS_SCHOOL = re.compile(r"\bUniversity of (?:the )?Chinese Academy of Sciences\b", re.IGNORECASE)
_UMBRELLA = re.compile(      # 여러 연구소를 거느린 기관: 연구소 이름과 함께 보인다
    r"\bAcademy of\b|\bAcadem(?:ia|y)\b|\bCNRS\b|\bCentre National de la Recherche|\bINSERM\b|\bCSIC\b|\bConsejo Superior\b|"
    r"\bNational Institutes of Health\b|\bNational Research Council\b|\bConsiglio Nazionale\b|\bLeibniz Association\b|"
    r"\bAgricultural Research Service\b|\bDepartment of Agriculture\b|\b(?:NIH|RIKEN|CNR|INRAE?|Helmholtz|USDA|CSIRO)\b|"
    r"^Ministry of\b", re.IGNORECASE)
_ORGANIZATION = re.compile(
    r"\bInstitut|\bIstitut|\bCent(?:er|re|ro|rum)\b|\bHospital|\bH[oô]pital|\bOspedale\b|\bKlinik|\bClinic|"
    r"\bInfirmary\b|\bLaborator(?:y|ies)\b|\bFundaci|\bHealth\b.*\b(?:System|Trust|Service)|"
    r"\b(?:CHU|CHRU|CHUV|EMBL|HHMI|Museum|Foundation|Fondazione|College|Medical School|Biohub|Planck|Observatory|Agency|"
    r"Administration|Therapeutics)\b|\bPharma|\bBiotech|\bGenomics$|"
    r"\b(?:Inc|Ltd|LLC|GmbH|Corp(?:oration)?|Limited|Company|S\.A|B\.V|BV)\b\.?$", re.IGNORECASE)
_PART = re.compile(          # 기관 안의 부서: 다른 이름이 없을 때만 쓴다
    r"^(?:the\s+)?(?:[\w&'’-]+\s+){0,4}?(?:Departments?|Dept|Departamento|Dipartimento|Département|Abteilung|Division|"
    r"Section|Unit|Unité|Branch|Program(?:me)?|Facult\w*|Chair|School|College|Laborator(?:y|ies)|Laboratoire|Lab|Service|"
    r"Office)\b\.?\s+(?:of|for|in|de|di|d['’])|"
    r"\bKey Lab|\bEngineering Research Cent|\bInnovation Cent|\bJoint Laborator|\bClinical Research Cent", re.IGNORECASE)
_PART_END = re.compile(r"\b(?:Department|Division|Unit|Section|Branch|Program(?:me)?|Group|Team|Core|Platform|Faculty)$",
                       re.IGNORECASE)
_SYSTEMS = re.compile(       # 캠퍼스마다 다른 대학이라 뒤의 캠퍼스 이름까지 보인다
    r"^(?:University of (?:California|Texas|North Carolina|Illinois|Wisconsin|Colorado|Massachusetts|Maryland|Nebraska|"
    r"Missouri|Tennessee|Alabama|Nevada|Alaska|Arkansas|Michigan|Hawaii|Houston)|(?:State|City) University of New York)$")

_EMAIL = re.compile(r"\(?\s*\b[\w.+'’-]+\s?@\s?[\w-]+(?:\s?\.\s?[\w-]+)+\s*\)?")
_ADDRESS_NOTE = re.compile(r"\b(?:Electronic address(?:es)?|E-?mail(?: address(?:es)?)?|"
                           r"Correspond(?:ence|ing author)[^:;,.]{0,30})\s*:?", re.IGNORECASE)
_TAG = re.compile(r"</?[A-Za-z][^<>]{0,60}>")


def clean(text) -> str:
    """기록해 둘 소속 글: 메일 주소와 'Electronic address:', 태그, 남은 문장부호를 지운다."""
    s = _TAG.sub(" ", html.unescape(str(text or "")))
    s = _ADDRESS_NOTE.sub(" ", _EMAIL.sub(" ", s))
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"\s+([,;.])", r"\1", s)
    s = re.sub(r"[,;.]\s*(?:[,;.]\s*)+", lambda m: next((c for c in ";," if c in m.group(0)), ".") + " ", s)
    return s.strip(" .,;:")


def add(texts: Iterable[str], affiliations: list[str]) -> list[int]:
    """저자 한 명의 소속 글들을 논문의 소속 목록에 더하고 (같은 글은 한 번만) 그 자리들을 돌려준다 (Author.places)."""
    places: list[int] = []
    for text in filter(None, map(clean, texts)):
        if text not in affiliations:
            affiliations.append(text)
        if affiliations.index(text) not in places:
            places.append(affiliations.index(text))
    return places


_CUT_OFF = re.compile(r"^\w+ (?:of|for|and)$", re.IGNORECASE)      # 원문이 잘려 'Institute of' 로 끝난 조각은 버린다


def _segments(chunk: str) -> list[str]:
    """쉼표로 나눈 조각. 괄호 안의 쉼표에서는 나누지 않고, 'Inc.' 'Ltd' 는 앞의 회사 이름에 붙인다."""
    out, depth, cur = [], 0, ""
    for c in chunk:
        if c in "([":
            depth += 1
        elif c in ")]" and depth:
            depth -= 1
        if c == "," and not depth:
            out.append(cur)
            cur = ""
        else:
            cur += c
    joined: list[str] = []
    for s in (x.strip(" .:") for x in out + [cur]):
        if not s or _CUT_OFF.search(s):
            continue
        part, _, unit = re.sub(r"\s[-–—]\s", "\n", s, count=1).partition("\n")
        if unit and _PART.search(part) and _rank(unit) >= 2:       # 'Departments of … - Penn Epigenetics Institute'
            joined += [part, unit]
        elif joined and re.fullmatch(r"Inc|Ltd|LLC|Co|Corp|GmbH|Limited|S\.A|B\.V", s, re.IGNORECASE):
            joined[-1] += f", {s}"
        else:
            joined.append(s)
    return joined


def _country(segments: list[str]) -> str:
    """끝에서부터 나라를 찾는다. 없으면 미국의 주 이름으로 짐작하고, 그것도 없으면 ""."""
    tail = [re.sub(r"\([^)]*\)", " ", s).strip() for s in segments[-4:]]
    for area in ("Taiwan", "Hong Kong"):          # 'Taiwan, R.O.C.', 'Hong Kong SAR, China'
        if any(re.search(rf"\b{area}\b", s) for s in tail):
            return area
    for s in reversed(tail):
        if _STATE.search(s):
            return "USA"
        found = _COUNTRY.findall(s)
        if found:
            return COUNTRY[found[-1]]
    return ""


_IN_UNIVERSITY = re.compile(     # 'The First Affiliated Hospital of Sun Yat-sen University' → 'Sun Yat-sen University'
    r"\b(?:hospitals?|cent(?:er|re)|clinics?|institute|college|school|laboratory|affiliated)\b.*"
    r"\b(?<!University )(?:of|to|at|by|with)\s+(?:the\s+)?"
    r"((?:[A-ZÀ-Þ][\w'’.&-]*\s+(?:(?:and|for)\s+)?){0,6}?Universit(?:y|ies|é|à|ät)\b.*)$", re.IGNORECASE)
_SCHOOL_AFTER = re.compile(      # 'Tongji University School of Medicine' → 'Tongji University'
    r"^(.*\S\s+University(?:\s+of(?:\s+[A-Z][\w'’.-]+){1,3}?)?|University\s+of(?:\s+[A-Z][\w'’.-]+){1,3}?)\s+"
    r"(?:[A-Z][\w'’.&-]+\s+){0,2}?(?:School|College|Faculty|Institute|Department|Division|Program)\s+(?:of|for)\b.*$")
_UNIT_CODE = re.compile(r"\s*\b(?:UMR|USR|UPR|UMS|ERL|FRE|SNC|U)[ _-]?[A-Z]?\s?\d[\w/-]*")     # CNRS UMR3738


def _clip(name: str, limit: int = MAX_NAME) -> str:
    return name if len(name) <= limit else name[:limit].rsplit(" ", 1)[0].rstrip(" ,-") + "…"


def _trim(name: str) -> str:
    """기관 이름 다듬기: 괄호의 약칭, 앞의 The, 뒤에 붙은 단과대학 이름을 뗀다."""
    inside = re.search(r"\(([^()]*\bUniversit[^()]*)\)", name)
    before = name.split("(")[0].strip()
    if inside and not _UNIVERSITY.search(re.sub(r"\([^()]*\)", "", name)):
        name = inside.group(1)                  # Key Laboratory of Assisted Reproduction (Peking University)
    elif _UNIVERSITY.search(before) and not _UNIVERSITY_PLACE.search(before):
        name = before                           # Universidade Federal do Pampa (UNIPAMPA) Uruguaiana …
    else:
        name = re.sub(r"\s*\([^()]*\)", "", name).strip()
    if "/" in name and _UNIVERSITY.search(name):
        name = next(x for x in name.split("/") if _UNIVERSITY.search(x)).strip()
    m = _IN_UNIVERSITY.search(name)
    if m and not re.match(r"(?:the\s+)?universit", name, re.IGNORECASE):
        name = m.group(1)
    m = _SCHOOL_AFTER.match(name)
    if m:
        name = m.group(1)
    name = re.sub(r"(\bUniversit.*\w{3})\.\s+[A-Z].*$", r"\1", name)         # University of Chicago. Chicago
    name = _UNIT_CODE.sub("", name) if _UMBRELLA.search(name) else name
    name = re.sub(r"\s+(?:[A-Z]{0,2}\d{3,}|[A-Z]{1,2}\d{1,2}[A-Z]? \d[A-Z]{2})\b.*$", "", name)      # 뒤에 붙은 우편번호
    name = re.sub(r"(?:,?\s+(?:Co|Inc|Ltd|LLC|Corp|GmbH|Limited)\b\.?)+$", "", name)       # New England Biolabs, Inc.
    name = re.sub(r"^(?:and|&|at|from|affiliated (?:with|to))\s+", "", name.strip(" .,:-"), flags=re.IGNORECASE)
    return re.sub(r"^the\s+(?=\S+\s)", "", name, flags=re.IGNORECASE)


def _rank(segment: str) -> int:
    """기관다운 정도. 5 대학 · 4 대학 병원 · 3 학술원·연구회 · 2 연구소·병원·회사 · 1 부서 · 0 그 밖(도시, 주소, 낯선 이름)."""
    organization = bool(_ORGANIZATION.search(segment))
    if _STREET.search(segment) and not organization:
        return 0
    if _CAS_SCHOOL.search(segment):
        return 2                                # 중국과학원 연구소마다 함께 적는 대학원: 연구소 이름을 먼저
    if _UNIVERSITY.search(segment):
        return 4 if _UNIVERSITY_PLACE.search(_trim(segment)) else 5
    if _UMBRELLA.search(segment):
        return 3
    if _PART.search(segment) or (_PART_END.search(segment) and not organization):
        return 1
    return 2 if organization else 0


def _institution(segments: list[str]) -> str:
    ranks = [_rank(s) for s in segments]
    best = max(ranks, default=0)
    at = [i for i, r in enumerate(ranks) if r == best]
    if best >= 4:
        i = next((i for i in at if not _PART.search(_trim(segments[i]))), at[0])
        name = _trim(segments[i])
        campus = segments[i + 1] if i + 1 < len(segments) else ""
        if _SYSTEMS.match(name) and re.fullmatch(r"[A-Z][a-z]+(?:[ -][A-Z][a-z]+)*", campus) \
                and campus not in COUNTRY and campus not in _STATES:
            name += f", {campus}"               # University of California, San Francisco
        return _clip(name)
    if best == 3:
        umbrella = _trim(segments[at[0]])
        units = [_trim(s) for s, r in zip(segments[:at[0]], ranks) if r == 2]
        if units and len(units[-1]) + len(umbrella) <= MAX_PAIR:
            return f"{units[-1]}, {umbrella}"
        return _clip(umbrella)
    if best == 2:
        return _clip(_trim(segments[at[-1]]))   # 뒤로 갈수록 큰 기관
    body = [(s, r) for s, r in zip(segments, ranks) if not re.search(r"\d", s) and not _place(s)]
    body = body[:-1] if len(body) > 1 else body                   # 맨 끝은 도시
    names = [s for s, r in body if r == 0] or [s for s, _ in reversed(body)] or segments
    return _clip(_trim(names[0]))


def _place(segment: str) -> bool:
    """나라나 주(州)·성(省)만 적은 조각."""
    return segment in COUNTRY or segment in _PROVINCES or bool(_STATE.search(segment))


def short(text: str) -> list[str]:
    """소속 글 하나 → ['기관, 나라'] (한 글에 소속이 여럿이면 여럿, 같은 곳은 한 번만)."""
    groups: list[list[str]] = []
    for c in filter(None, map(_segments, clean(text).split(";"))):
        if groups and (max(map(_rank, c)) < 2 or max(map(_rank, groups[-1])) < 2):
            groups[-1] += c      # 기관 이름이 없는 조각은 옆 조각과 한 소속: 'McGill University; Montreal, Canada'
        else:
            groups.append(list(c))
    out: list[str] = []
    for g in groups:
        name = _institution(g)
        country = _country(g) or _country(groups[-1])
        line = _with_country(name, country)
        if line and line not in out:
            out.append(line)
    return out


def _with_country(name: str, country: str) -> str:
    if not country or not name:
        return name or country
    if name.endswith(country):
        bare = name[:-len(country)].rstrip(" ,")
        if not bare or re.search(r"\b(?:of|de|do|di|the|in|and|&)$", bare):
            return name          # University of Science and Technology of China
        name = bare
    return f"{name}, {country}"


def _same_place(name: str) -> tuple[str, str]:
    """(견줄 이름, 나라). 대소문자·쉼표·the·at 만 다르면 같은 곳: 'University of California Berkeley'."""
    head, _, tail = name.rpartition(", ")
    bare, country = (head, tail) if tail in _COUNTRY_NAMES else (name, "")
    return " ".join(w for w in re.findall(r"\w+", bare.lower()) if w not in ("the", "at")), country


def _merged(names: list[str]) -> dict[str, str]:
    """같은 곳을 조금 다르게 적은 이름을 하나로. → {이름: 메일에 보일 이름}. 먼저 나온 것을 쓰되 나라가 적힌 쪽이 우선."""
    first: dict[tuple[str, str], str] = {}
    located: dict[str, str] = {}
    for name in names:
        bare, country = _same_place(name)
        first.setdefault((bare, country), name)
        if country:
            located.setdefault(bare, name)
    return {name: first[bare, country] if country else located.get(bare, first[bare, ""])
            for name in names for bare, country in [_same_place(name)]}


def numbered(paper: Paper, shown: list[int]) -> tuple[list[str], dict[int, list[int]], int]:
    """메일에 보일 저자들(shown: 저자 차례)의 소속. → (기관들, {저자: 그 저자의 소속 번호(1부터)}, 자리가 모자라 뺀 기관 수).

    소속이 많으면 마지막 저자(교신저자 자리)와 앞 저자부터 한 곳씩 고르고, 자리가 남으면 두 번째 소속도 넣는다."""
    texts = [short(t) for t in paper.affiliations]
    same = _merged([name for names in texts for name in names])
    each = {i: list(dict.fromkeys(same[name] for k in paper.authors[i].places if k < len(texts) for name in texts[k]))
            for i in shown}
    order = [*shown[-1:], *shown[:-1]]
    ranked = dict.fromkeys(each[i][nth] for nth in range(max(map(len, each.values()), default=0))
                           for i in order if nth < len(each[i]))
    kept = set(list(ranked)[:MAX_PLACES])
    names = list(dict.fromkeys(name for i in shown for name in each[i] if name in kept))
    return names, {i: [names.index(n) + 1 for n in each[i] if n in kept] for i in shown}, len(ranked) - len(kept)
