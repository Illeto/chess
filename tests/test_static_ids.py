"""Every element id a page script looks up must exist in that page (or its script).

A merge once paired old scripts with new templates; pages loaded with HTTP 200 and
then crashed in the browser, which no server-side test noticed. Pictures are checked too.
"""

import re
import unittest
import xml.etree.ElementTree as ElementTree
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"
LOOKUP = re.compile(r"""(?:getElementById\(\s*["']|\$\(\s*["']#)([A-Za-z][\w-]*)["']""")


class StaticIdTests(unittest.TestCase):
    def test_script_ids_exist_in_templates(self) -> None:
        checked = 0
        for template in sorted((WEB / "templates").glob("*.html")):
            html = template.read_text(encoding="utf-8")
            for name in re.findall(r"filename='([\w-]+\.js)'", html):
                script = (WEB / "static" / name).read_text(encoding="utf-8")
                for wanted in sorted(set(LOOKUP.findall(script))):
                    checked += 1
                    with self.subTest(template=template.name, script=name, id=wanted):
                        self.assertRegex(html + script, rf"""id=\\?["']{wanted}\\?["']""")
        self.assertGreater(checked, 10)

    def test_pictures_are_well_formed(self) -> None:
        # A browser shows nothing at all for a broken SVG, and says nothing either.
        pictures = sorted((WEB / "static").rglob("*.svg"))
        self.assertGreater(len(pictures), 2)
        for picture in pictures:
            with self.subTest(picture=picture.name):
                ElementTree.parse(picture)


if __name__ == "__main__":
    unittest.main()
