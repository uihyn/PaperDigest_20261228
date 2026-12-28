"""저자 소속: 긴 주소에서 메일 주소 지우기, '기관, 나라'로 줄이기, 보일 소속에 번호 매기기."""

import unittest

from paperdigest import affiliation
from paperdigest.models import Author, Paper


class CleanTest(unittest.TestCase):
    def test_addresses_are_removed(self):
        self.assertEqual(affiliation.clean("Department of Biology, McGill University, Montreal, Canada. "
                                           "Electronic address: some.one@example.org."),
                         "Department of Biology, McGill University, Montreal, Canada")
        self.assertEqual(affiliation.clean("Institute of Molecular Biology, Mainz, Germany a.b@example.org."),
                         "Institute of Molecular Biology, Mainz, Germany")
        self.assertEqual(affiliation.clean("Example Univ. (some-one @ example.ac.kr), Seoul , South Korea ;"),
                         "Example Univ, Seoul, South Korea")

    def test_markup_and_empty(self):
        self.assertEqual(affiliation.clean("<label>1</label> Keio University &amp; RIKEN, Japan"), "1 Keio University & RIKEN, Japan")
        self.assertEqual(affiliation.clean(None), "")
        self.assertEqual(affiliation.clean("Electronic address: a@example.org"), "")


class ShortTest(unittest.TestCase):
    CASES = {
        # 대학을 먼저 고르고 학과·주소는 뺀다
        "Department of Molecular Genetics, University of Toronto, Toronto, ON M5G 1M1, Canada": ["University of Toronto, Canada"],
        "Department of Biology, McGill University; Montreal, H3A 1B1, Canada": ["McGill University, Canada"],
        "RNA Therapeutics Institute, University of Massachusetts Chan Medical School, Worcester, MA 01605":
            ["University of Massachusetts Chan Medical School, USA"],
        "Division of Biological Sciences, University of California, San Diego, La Jolla, CA 92093, USA":
            ["University of California, San Diego, USA"],
        "Tongji University School of Medicine, 1239 Siping Road, Shanghai, China": ["Tongji University, China"],
        "The First Affiliated Hospital of Sun Yat-sen University, Guangzhou, P.R. China": ["Sun Yat-sen University, China"],
        "School of Life Sciences, University of Science and Technology of China, Hefei 230027, China":
            ["University of Science and Technology of China"],
        # 대학이 없으면 연구소·병원·회사
        "Biology of Non-coding RNA group, Institute of Molecular Biology, Mainz, Germany": ["Institute of Molecular Biology, Germany"],
        "New England Biolabs, Inc., Ipswich, MA 01938, USA": ["New England Biolabs, USA"],
        "Kunming Institute of Zoology, Chinese Academy of Sciences, Kunming 650223, Yunnan, China":
            ["Kunming Institute of Zoology, Chinese Academy of Sciences, China"],
        # 한 글에 여러 곳
        "Department of Biology, Stanford University, Stanford, CA, USA; Howard Hughes Medical Institute, Chevy Chase, MD, USA":
            ["Stanford University, USA", "Howard Hughes Medical Institute, USA"],
        # 나라를 모르거나 원문이 잘린 글
        "Institute of Physics, Academia Sinica, Taipei, Taiwan, R.O.C.": ["Institute of Physics, Academia Sinica, Taiwan"],
        "Departments of Genetics and Pediatrics - Penn Epigenetics Institute, Institute of": ["Penn Epigenetics Institute"],
        # 나라 이름이 든 지역 이름
        "School of Life Sciences, Inner Mongolia University, Hohhot": ["Inner Mongolia University, China"],
        "Department of Biology, MSC03, Albuquerque, New Mexico": ["Department of Biology, USA"],
        "": [],
    }

    def test_cases(self):
        for text, want in self.CASES.items():
            with self.subTest(text=text):
                self.assertEqual(affiliation.short(text), want)


def paper(*authors: list[str]) -> Paper:
    """저자마다 소속 글 목록을 주면 논문 하나."""
    p = Paper(key="MED:1")
    p.authors = [Author(last=f"A{i}", places=affiliation.add(texts, p.affiliations)) for i, texts in enumerate(authors)]
    return p


class NumberedTest(unittest.TestCase):
    def test_numbers_follow_author_order(self):
        p = paper(["Dept A, Kyoto University, Kyoto, Japan"], ["Yale University, USA", "Dept B, Kyoto University, Kyoto, Japan"],
                  [], ["Yale University, USA"])
        self.assertEqual(p.affiliations, ["Dept A, Kyoto University, Kyoto, Japan", "Yale University, USA",
                                          "Dept B, Kyoto University, Kyoto, Japan"])
        self.assertEqual(affiliation.numbered(p, [0, 1, 2, 3]),            # 학과만 다른 같은 대학은 한 번호로
                         (["Kyoto University, Japan", "Yale University, USA"], {0: [1], 1: [2, 1], 2: [], 3: [2]}, 0))
        self.assertEqual(affiliation.numbered(p, [3]), (["Yale University, USA"], {3: [1]}, 0))
        self.assertEqual(affiliation.numbered(paper([], []), [0, 1]), ([], {0: [], 1: []}, 0))

    def test_same_place_written_differently(self):
        p = paper(["University of California Berkeley"], ["University of California, Berkeley, USA"],
                  ["The University of California at Berkeley"], ["Institute of Molecular Biology, Germany"],
                  ["Institute of Molecular Biology, Taiwan"])
        self.assertEqual(affiliation.numbered(p, list(range(5))),          # 나라가 적힌 쪽을 쓰고, 나라가 다르면 다른 곳
                         (["University of California, Berkeley, USA", "Institute of Molecular Biology, Germany",
                           "Institute of Molecular Biology, Taiwan"], {0: [1], 1: [1], 2: [1], 3: [2], 4: [3]}, 0))

    def test_many_places_keep_last_author(self):
        """소속이 너무 많으면 마지막 저자(교신저자 자리)와 저자마다 첫 소속을 남긴다."""
        names = ["Yale", "Duke", "Brown", "Rice", "Emory", "Tufts", "Drexel"]
        p = paper([f"{names[0]} University, USA", "Osaka University, Japan"], *([f"{n} University, USA"] for n in names[1:]))
        places, numbers, more = affiliation.numbered(p, list(range(7)))
        self.assertEqual(places, [f"{n} University, USA" for n in ("Yale", "Duke", "Brown", "Rice", "Emory", "Drexel")])
        self.assertEqual((numbers[0], numbers[5], numbers[6], more), ([1], [], [6], 2))


if __name__ == "__main__":
    unittest.main()
