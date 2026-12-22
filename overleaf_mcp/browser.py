"""Find and compile projects, which Overleaf's Git access can't do.

Overleaf has no public API for these. Each call runs one short script with the zenius CLI
(https://github.com/zhuconv/zenius): in the user's own Zen browser, signed in to Overleaf, it opens
a background tab, sends the requests Overleaf's web pages send, and closes the tab.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

SCRIPT_TIMEOUT = 600  # past the scripts' own limits, so that they always close their tab
MAX_PROJECTS = 20
MAX_ERRORS = 20
MAX_WARNINGS = 30

_RESULT = "overleaf-mcp result: "

# Every script starts on a small Overleaf page, so its requests carry the user's sign-in.
_OPEN = """
const task = await taskSpace(`${input.title} ${Math.random().toString(16).slice(2, 6)}`);
try {
  const page = (await task.pages())[0];
  await page.goto("https://www.overleaf.com/robots.txt", { timeout: 30000 });
  const get = (path) => page.fetch(path, { timeout: 60000 });
  // Overleaf's pages carry their data in <meta name="ol-..."> tags.
  const meta = (html, name) =>
    page.evaluate(
      ([html, name]) =>
        new DOMParser().parseFromString(html, "text/html").querySelector(`meta[name="${name}"]`)
          ?.content,
      [html, name],
    );
  const post = async (path, csrf, body, timeout) => {
    const res = await page.fetch(path, {
      method: "POST",
      headers: { "content-type": "application/json", "x-csrf-token": csrf },
      body: JSON.stringify(body),
      timeout,
    });
    if (!res.ok) throw new Error(`Overleaf answered ${res.status} to ${path}`);
    return JSON.parse(res.body);
  };
  const done = (result) => console.log(input.marker + JSON.stringify(result));
"""

_CLOSE = """
} finally {
  await task.finish({ keep: [] });
}
"""

_FIND = """
  const home = await get("/project");
  if (new URL(home.url).pathname.startsWith("/login")) {
    throw new Error("Zen isn't signed in to Overleaf. Ask the user to sign in there.");
  }
  if (!home.ok) throw new Error(`Overleaf answered ${home.status} for the project list`);
  // Overleaf leaves the list out of the page when it takes too long to gather.
  const { projects } =
    JSON.parse((await meta(home.body, "ol-prefetchedProjectsBlob")) || "null") ??
    (await post("/api/project", await meta(home.body, "ol-csrfToken"), {}, 60000));
  done(
    projects
      .filter((p) => !p.trashed)
      .map(({ id, name, accessLevel, lastUpdated, archived }) => ({
        id, name, accessLevel, lastUpdated, archived,
      })),
  );
"""

_COMPILE = """
  const editor = await get(`/project/${input.project}`);
  if (!editor.ok) {
    throw new Error(
      `Overleaf answered ${editor.status} for this project: there is no such project, the ` +
        "account signed in in Zen can't open it, or Zen isn't signed in to Overleaf",
    );
  }
  const csrf = await meta(editor.body, "ol-csrfToken");
  const compile = () =>
    post(
      `/project/${input.project}/compile`,
      csrf,
      { check: "silent", draft: false, incrementalCompilesEnabled: true, stopOnFirstError: false },
      270000,
    );
  let result = await compile();
  // Someone else's compile, such as the web editor's own, is running or has only just ended.
  const busy = ["compile-in-progress", "too-recently-compiled"];
  for (let i = 0; i < 10 && busy.includes(result.status); i++) {
    await new Promise((resolve) => setTimeout(resolve, 3000));
    result = await compile();
  }
  const query = new URLSearchParams({
    compileGroup: result.compileGroup ?? "",
    clsiserverid: result.clsiServerId ?? "",
  });
  const read = async (path) => {
    const file = result.outputFiles?.find((f) => f.path === path);
    const res = file && (await get(`${file.url}?${query}`));
    return res?.ok ? res.body : "";
  };
  done({
    status: result.status,
    log: await read("output.log"),
    bibliography: await read("output.blg"),
  });
"""


def _run_script(body: str, **values: str) -> Any:
    command = shutil.which("zenius") or os.path.expanduser("~/.local/bin/zenius")
    if not os.path.isfile(command):
        raise RuntimeError(
            "This needs zenius, which isn't installed on this computer "
            "(https://github.com/zhuconv/zenius)."
        )
    script = f"const input = {json.dumps({**values, 'marker': _RESULT})};{_OPEN}{body}{_CLOSE}"
    try:
        run = subprocess.run(  # noqa: S603
            [command, "nodejs"],
            input=script,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=SCRIPT_TIMEOUT,
            cwd=Path.home(),
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"zenius gave no answer within {SCRIPT_TIMEOUT} seconds.") from None
    for line in run.stdout.splitlines():
        if line.startswith(_RESULT):
            return json.loads(line.removeprefix(_RESULT))
    reason = next((line for line in run.stderr.splitlines() if line.strip()), "it printed nothing")
    raise RuntimeError(f"zenius failed: {reason.removeprefix('Error: ')}")


def find_project(name: str, allowed: set[str]) -> str:
    """List the projects whose names hold every word of name, the latest change first."""
    words = name.casefold().split()
    found = [
        project
        for project in _run_script(_FIND, title="Find Overleaf project")
        if all(word in project["name"].casefold() for word in words)
        and (not allowed or project["id"] in allowed)
    ]
    if not found:
        return (
            f"No project name holds every word of '{name}'. Try fewer words, or no name at all for "
            "the latest projects."
        )
    found.sort(key=lambda project: str(project["lastUpdated"]), reverse=True)
    listed = json.dumps(
        [
            {
                "project_id": project["id"],
                "name": project["name"],
                "access": project["accessLevel"],
                "last_changed": project["lastUpdated"],
                **({"archived": True} if project["archived"] else {}),
            }
            for project in found[:MAX_PROJECTS]
        ],
        indent=2,
        ensure_ascii=False,
    )
    if len(found) > MAX_PROJECTS:
        listed += f"\n{len(found) - MAX_PROJECTS} more match; add a word to narrow it down."
    return listed


def compile_project(project_id: str) -> str:
    """Compile a project on Overleaf and describe the outcome."""
    result = _run_script(_COMPILE, title="Compile on Overleaf", project=project_id)
    return describe_compile(result["status"], result["log"], result["bibliography"])


def describe_compile(status: str, log: str, bibliography: str = "") -> str:
    """Sum up a compile: whether there is a PDF, then the errors and the warnings."""
    errors, warnings = _read_log(log)
    errors += _read_bibliography_log(bibliography)
    pages = re.search(r"^Output written on .*\((\d+) pages?", log, re.MULTILINE)
    if status == "success" and pages:
        summary = f"Overleaf made a PDF of {pages[1]} page{'' if pages[1] == '1' else 's'}."
    elif status == "success":
        summary = "Overleaf made a PDF."
    elif status == "timedout":
        summary = "No PDF: the compile ran past Overleaf's time limit."
    else:
        summary = f"No PDF: Overleaf reported '{status}'."
    return "\n".join(
        [
            summary,
            *_listed("Errors", errors, MAX_ERRORS),
            *_listed("Warnings", warnings, MAX_WARNINGS),
        ]
    )


def _listed(title: str, items: list[str], limit: int) -> list[str]:
    items = list(dict.fromkeys(items))
    lines = [f"{title}: {len(items) or 'none'}", *(f"- {item}" for item in items[:limit])]
    if len(items) > limit:
        lines.append(f"- and {len(items) - limit} more")
    return lines


def _read_log(log: str) -> tuple[list[str], list[str]]:
    """Read the errors and warnings from a LaTeX log, each with its file and line.

    TeX prints "(path" when it opens a file and ")" when it closes it, so the last file still open
    is the one a message is about.
    """
    errors: list[str] = []
    warnings: list[str] = []
    open_files: list[str] = []
    other_parens = 0
    lines = log.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        file = open_files[-1].removeprefix("./") if open_files else ""
        # "! message", or "file:line: message" when the project asks TeX for that form.
        if error := re.match(r"(?:!|(\S+\.\w+):(\d+):) +(.+)", line):
            place = f"{error[1].removeprefix('./')}:{error[2]}" if error[1] else file
            message = error[3]
            # The source line follows as "l.<number> <text up to the error>".
            for offset, later in enumerate(lines[index : index + 40]):
                if later.startswith("! "):
                    break
                if source := re.match(r"l\.(\d+) ?(.*)", later):
                    place = place if error[1] else f"{file}:{source[1]}"
                    message += f" At: {source[2].strip()}" if source[2].strip() else ""
                    index += offset + 2  # the rest of the source line comes after it
                    break
            errors.append(f"{place}: {message}" if place else message)
        elif warning := re.match(r"(?:LaTeX|(?:Package|Class) (\S+)) Warning: (.*)", line):
            message = warning[2]
            while index < len(lines) and warning[1] and lines[index].startswith(f"({warning[1]})"):
                message += " " + lines[index].removeprefix(f"({warning[1]})").strip()
                index += 1
            if not re.match(r"There were undefined|Label\(s\) may have changed", message):
                source = re.search(r" on input line (\d+)\.?$", message)
                place = f"{file}:{source[1]}" if source else file
                message = message[: source.start()] if source else message
                warnings.append(f"{place}: {message}" if place else message)
        elif box := re.match(r"Overfull \\hbox \(([\d.]+)pt too wide\).*? lines? (\d+)", line):
            warnings.append(f"{file}:{box[2]}: text runs {float(box[1]):.1f}pt past the margin")
            index = _next_blank(lines, index)
        elif re.match(r"(Over|Under)full ", line):
            index = _next_blank(lines, index)
        else:
            for token in re.finditer(r'\(("[^"]+"|[^\s()"]*)|\)', line):
                if token[0] != ")":
                    path = token[1].strip('"')
                    if re.search(r"/.*\.\w+$", path):
                        open_files.append(path)
                    else:
                        other_parens += 1
                elif other_parens:
                    other_parens -= 1
                elif open_files:
                    open_files.pop()
    return errors, warnings


def _next_blank(lines: list[str], index: int) -> int:
    """Skip the typeset text shown after a box message; its parentheses aren't files."""
    while index < len(lines) and lines[index].strip():
        index += 1
    return index


def _read_bibliography_log(log: str) -> list[str]:
    """Read the errors BibTeX and Biber found in .bib files; LaTeX's own log omits them."""
    errors = re.findall(r"^.*\bERROR - (.*)$", log, re.MULTILINE)
    for text, line, file in re.findall(
        r"^(?:(.+)\n?)?---line (\d+) of file (\S+)", log, re.MULTILINE
    ):
        errors.append(f"{file}:{line}: {text.strip()}")
    return errors
