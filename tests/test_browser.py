import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from overleaf_mcp import browser
from overleaf_mcp.client import OverleafClient
from overleaf_mcp.config import config

PROJECT_ID = "a" * 24


def project(name: str, changed: str, **more: object) -> dict[str, object]:
    return {
        "id": f"id of {name}",
        "name": name,
        "accessLevel": "owner",
        "lastUpdated": changed,
        "archived": False,
        **more,
    }


class TestZeniusCall(unittest.TestCase):
    """How a script reaches zenius and its answer comes back, with a stand-in for zenius."""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        path = f"{self.folder}{os.pathsep}/usr/bin{os.pathsep}/bin"
        self.enterContext(patch.dict(os.environ, PATH=path, HOME=str(self.folder)))

    def answer_with(self, shell: str) -> None:
        command = self.folder / "zenius"
        command.write_text(f'#!/bin/sh\ncat > "{self.folder}/script.js"\n{shell}\n')
        command.chmod(0o755)

    def test_reads_the_result_among_other_output(self):
        self.answer_with('echo a notice; echo \'overleaf-mcp result: {"status": "ok"}\'; echo more')
        result = browser._run_script("BODY", title='A "quoted" title')

        self.assertEqual(result, {"status": "ok"})
        script = (self.folder / "script.js").read_text()
        first_line = script.splitlines()[0]
        values = json.loads(first_line.removeprefix("const input = ").removesuffix(";"))
        self.assertEqual(values["title"], 'A "quoted" title')
        self.assertIn("BODY", script)

    def test_passes_on_the_reason_of_a_failure(self):
        self.answer_with(
            'echo "Error: Zen isn\'t signed in to Overleaf." >&2\n'
            "echo '    at script.js:1' >&2\n"
            "exit 1"
        )
        with self.assertRaisesRegex(
            RuntimeError, "^zenius failed: Zen isn't signed in to Overleaf.$"
        ):
            browser._run_script("BODY", title="t")

    def test_says_when_zenius_is_missing(self):
        with self.assertRaisesRegex(RuntimeError, "zenius, which isn't installed"):
            browser._run_script("BODY", title="t")


class TestFindProject(unittest.TestCase):
    def find(
        self, name: str, projects: list[dict[str, object]], allowed: set[str] | None = None
    ) -> str:
        with patch.object(browser, "_run_script", return_value=projects):
            return browser.find_project(name, allowed or set())

    def test_matches_every_word_in_any_order_and_case_newest_first(self):
        found = self.find(
            "neon ACL",
            [
                project("ACL 27 Neon", "2026-12-19"),
                project("ACL 27 Carbon", "2026-12-21"),
                project("acl 27 pi neon", "2026-12-22", archived=True),
            ],
        )
        self.assertEqual(
            json.loads(found),
            [
                {
                    "project_id": "id of acl 27 pi neon",
                    "name": "acl 27 pi neon",
                    "access": "owner",
                    "last_changed": "2026-12-22",
                    "archived": True,
                },
                {
                    "project_id": "id of ACL 27 Neon",
                    "name": "ACL 27 Neon",
                    "access": "owner",
                    "last_changed": "2026-12-19",
                },
            ],
        )

    def test_says_how_many_it_left_out(self):
        many = [project(f"paper {i}", f"2026-01-{i:02}") for i in range(1, 26)]
        listed, _, rest = self.find("", many).rpartition("\n")
        self.assertEqual(len(json.loads(listed)), browser.MAX_PROJECTS)
        self.assertEqual(rest, "5 more match; add a word to narrow it down.")

    def test_no_match(self):
        self.assertIn("No project name holds", self.find("zzz", [project("ACL", "2026")]))

    def test_keeps_to_the_allowlist(self):
        projects = [project("one", "2026"), project("two", "2026")]
        self.assertNotIn("two", self.find("", projects, {"id of one"}))

    def test_compile_checks_the_allowlist_before_it_opens_the_browser(self):
        with TemporaryDirectory() as folder:
            client = OverleafClient(repo_dir=folder, token="t", default_project_id="")
        with (
            patch.object(config, "OVERLEAF_ALLOWED_PROJECTS", "b" * 24),
            patch.object(browser, "_run_script") as run_script,
            self.assertRaisesRegex(ValueError, "not in the allowed project list"),
        ):
            client.compile_project(PROJECT_ID)
        run_script.assert_not_called()


class TestCreateAndLabel(unittest.TestCase):
    def setUp(self):
        self.run_script = self.enterContext(patch.object(browser, "_run_script"))
        with TemporaryDirectory() as folder:
            self.client = OverleafClient(repo_dir=folder, token="t", default_project_id="")

    def test_create_gives_the_id_and_the_link(self):
        self.run_script.return_value = PROJECT_ID
        self.assertEqual(
            self.client.create_project(" New paper "),
            f"Created 'New paper' with project_id {PROJECT_ID}, at "
            f"https://www.overleaf.com/project/{PROJECT_ID}",
        )
        values = self.run_script.call_args.kwargs
        self.assertEqual((values["name"], values["source"]), ("New paper", None))

    def test_create_can_copy_a_project(self):
        self.client.create_project("New paper", "b" * 24)
        self.assertEqual(self.run_script.call_args.kwargs["source"], "b" * 24)

    def test_create_stays_out_of_an_allowlist(self):
        with (
            patch.object(config, "OVERLEAF_ALLOWED_PROJECTS", PROJECT_ID),
            self.assertRaisesRegex(ValueError, "can't create one"),
        ):
            self.client.create_project("New paper")
        self.run_script.assert_not_called()

    def test_label_names_the_version(self):
        self.run_script.return_value = 31
        self.assertEqual(
            self.client.label_version("after rewrite ", PROJECT_ID),
            "Version 31, the current one, is labelled 'after rewrite'.",
        )
        self.assertEqual(self.run_script.call_args.kwargs["label"], "after rewrite")

    def test_empty_names_are_refused(self):
        with self.assertRaisesRegex(ValueError, "name must not be empty"):
            self.client.create_project(" ")
        with self.assertRaisesRegex(ValueError, "label must not be empty"):
            self.client.label_version("", PROJECT_ID)
        self.run_script.assert_not_called()


# Cut from real logs.
FAILED = r"""This is pdfTeX, Version 3.141592653-2.6-1.40.29 (TeX Live 2026)
**main.tex
(./main.tex
LaTeX2e <2026-06-01>
(/usr/local/texlive/2026/texmf-dist/tex/latex/base/article.cls
Document Class: article 2025/01/22 v1.4n Standard LaTeX document class
(/usr/local/texlive/2026/texmf-dist/tex/latex/base/size10.clo
File: size10.clo 2025/01/22 v1.4n Standard LaTeX file (size option)
)
) (./sections/intro.tex
! Undefined control sequence.
l.2 An \undefinedmacro
                       here.
The control sequence at the end of the top line
of your error message was never \def'ed. If you have

Overfull \hbox (362.24234pt too wide) in paragraph at lines 2--4
[]\OT1/cmr/m/n/10 A very long un-break-able word (which is
 []

! LaTeX Error: Command \end{itemize} invalid in math mode.

See the LaTeX manual or LaTeX Companion for explanation.
Type  H <return>  for immediate help.
 ...

l.6 \end{itemize}

Your command was ignored.
)

LaTeX Warning: Reference `nowhere' on page 1 undefined on input line 6.


Package natbib Warning: Citation `ghost' on page 1 undefined on input line 6.


Package hyperref Warning: Token not allowed in a PDF string (Unicode):
(hyperref)                removing `math shift' on input line 7.

! LaTeX Error: File `missing-figure' not found.

l.8 \includegraphics{missing-figure}

! Emergency stop.
<*> main.tex

LaTeX Warning: There were undefined references.

)
"""
BIBTEX = """Database file #1: refs.bib
I was expecting a `,' or a `}'---line 3 of file refs.bib
 :   author = {B},
I couldn't open database file more.bib
---line 9 of file output.aux
Warning--I didn't find a database entry for "ghost"
"""


class TestDescribeCompile(unittest.TestCase):
    def test_errors_and_warnings_name_their_file_and_line(self):
        self.assertEqual(
            browser.describe_compile("failure", FAILED, BIBTEX).splitlines(),
            [
                "No PDF: Overleaf reported 'failure'.",
                "Errors: 6",
                r"- sections/intro.tex:2: Undefined control sequence. At: An \undefinedmacro",
                r"- sections/intro.tex:6: LaTeX Error: Command \end{itemize} invalid in math mode."
                r" At: \end{itemize}",
                "- main.tex:8: LaTeX Error: File `missing-figure' not found."
                r" At: \includegraphics{missing-figure}",
                "- main.tex: Emergency stop.",
                "- refs.bib:3: I was expecting a `,' or a `}'",
                "- output.aux:9: I couldn't open database file more.bib",
                "Warnings: 4",
                "- sections/intro.tex:2: text runs 362.2pt past the margin",
                "- main.tex:6: Reference `nowhere' on page 1 undefined",
                "- main.tex:6: Citation `ghost' on page 1 undefined",
                "- main.tex:7: Token not allowed in a PDF string (Unicode): removing `math shift'",
            ],
        )

    def test_files_are_named_from_the_projects_root(self):
        log = (
            "(./main.tex (../body/intro.tex\n"
            "! Undefined control sequence.\nl.2 An \\oops\n here\n)\n"
            "(/compile/output.bbl\nLaTeX Warning: Empty bibliography on input line 3.\n)\n"
            "! Undefined control sequence.\nl.9 \\oops\n"
        )
        blg = "Repeated entry---line 5 of file refs.bib\n"
        lines = browser.describe_compile("failure", log, blg, "iclr2026").splitlines()
        self.assertIn(r"- body/intro.tex:2: Undefined control sequence. At: An \oops", lines)
        self.assertIn(r"- iclr2026/main.tex:9: Undefined control sequence. At: \oops", lines)
        self.assertIn("- iclr2026/refs.bib:5: Repeated entry", lines)
        self.assertIn("- output.bbl:3: Empty bibliography", lines)

    def test_a_clean_compile(self):
        log = "(./main.tex [1] )\nOutput written on output.pdf (15 pages, 366919 bytes)."
        self.assertEqual(
            browser.describe_compile("success", log),
            "Overleaf made a PDF of 15 pages.\nErrors: none\nWarnings: none",
        )

    def test_the_form_that_starts_with_file_and_line(self):
        log = (
            "(./main.tex\n./sections/intro.tex:2: Undefined control sequence.\nl.2 An \\oops\n here"
        )
        self.assertIn(
            r"- sections/intro.tex:2: Undefined control sequence. At: An \oops",
            browser.describe_compile("failure", log),
        )

    def test_outcomes_without_a_log(self):
        self.assertIn("time limit", browser.describe_compile("timedout", ""))
        self.assertIn("'project-too-large'", browser.describe_compile("project-too-large", ""))

    def test_long_lists_are_cut(self):
        log = "\n".join(f"! Error number {i}." for i in range(50))
        lines = browser.describe_compile("failure", log).splitlines()
        self.assertEqual(lines[1], "Errors: 50")
        self.assertEqual(lines[2 + browser.MAX_ERRORS], f"- and {50 - browser.MAX_ERRORS} more")


if __name__ == "__main__":
    unittest.main()
