"""Every element id a page script looks up must exist in that page (or its script).

A merge once paired old scripts with new templates; pages loaded with HTTP 200 and
then crashed in the browser, which no server-side test noticed.
"""

import re
import unittest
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


if __name__ == "__main__":
    unittest.main()
