"""Find, create, compile and label projects, which Overleaf's Git access can't do.

Overleaf has no public API for these. Each call runs one short script with the zenius CLI
(https://github.com/zhuconv/zenius): in the user's own Zen browser, signed in to Overleaf, it opens
a background tab, sends the requests Overleaf's web pages send, and closes the tab.
"""

import json
import os
import posixpath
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
    if (!res.ok) {
      const why = res.body.trimStart().startsWith("<") ? "" : `: ${res.body.slice(0, 300)}`;
      throw new Error(`Overleaf answered ${res.status} to ${path}${why}`);
    }
    return JSON.parse(res.body);
  };
  const dashboard = async () => {
    const home = await get("/project");
    if (new URL(home.url).pathname.startsWith("/login")) {
      throw new Error("Zen isn't signed in to Overleaf. Ask the user to sign in there.");
    }
    if (!home.ok) throw new Error(`Overleaf answered ${home.status} for the project list`);
    const csrf = await meta(home.body, "ol-csrfToken");
    // Overleaf leaves the list out of the page when it takes too long to gather.
    const { projects } =
      JSON.parse((await meta(home.body, "ol-prefetchedProjectsBlob")) || "null") ??
      (await post("/api/project", csrf, {}, 60000));
    return { csrf, projects: projects.filter((p) => !p.trashed) };
  };
  // A project's own page, for the token its requests need. Says so when it can't be opened.
  const projectToken = async (id) => {
    const editor = await get(`/project/${id}`);
    if (!editor.ok) {
      throw new Error(
        `Overleaf answered ${editor.status} for this project: there is no such project, the ` +
          "account signed in in Zen can't open it, or Zen isn't signed in to Overleaf",
      );
    }
    return meta(editor.body, "ol-csrfToken");
  };
  const done = (result) => console.log(input.marker + JSON.stringify(result));
"""

_CLOSE = """
} finally {
  await task.finish({ keep: [] });
}
"""

_FIND = """
  const { projects } = await dashboard();
  done(
    projects.map(({ id, name, accessLevel, lastUpdated, archived }) => ({
      id, name, accessLevel, lastUpdated, archived,
    })),
  );
"""

_CREATE = """
  const { csrf, projects } = await dashboard();
  const same = projects.find((p) => p.name === input.name);
  if (same) {
    throw new Error(
      `Not created: there is already a project named "${same.name}", ${same.id}. Work in that ` +
        "one, or choose another name",
    );
  }
  const made = input.source
    ? await post(`/project/${input.source}/clone`, csrf, { projectName: input.name }, 180000)
    : await post("/project/new", csrf, { projectName: input.name, template: "none" }, 60000);
  done(made.project_id);
"""

_LABEL = """
  const csrf = await projectToken(input.project);
  const read = async (path) => {
    const res = await get(`/project/${input.project}/${path}`);
    if (!res.ok) throw new Error(`Overleaf answered ${res.status} for the project's history`);
    return JSON.parse(res.body);
  };
  const version = (await read("updates?min_count=1")).updates?.[0]?.toV;
  if (version === undefined) throw new Error("this project has no history yet");
  const same = (await read("labels")).find((l) => l.comment === input.label);
  if (same && same.version !== version) {
    throw new Error(
      `Not labelled: "${input.label}" already marks version ${same.version}, and the project is ` +
        `at version ${version} now. Choose another label`,
    );
  }
  if (!same) {
    await post(`/project/${input.project}/labels`, csrf, { comment: input.label, version }, 60000);
  }
  done(version);
"""

_COMPILE = """
  const csrf = await projectToken(input.project);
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
    // Its first line is "PWD /compile/<the main file's folder>".
    folder: (await read("output.fls")).split("\\n", 1)[0].replace(/^PWD \\/compile\\/?/, ""),
  });
"""


def _run_script(body: str, **values: str | None) -> Any:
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


def create_project(name: str, copy_from: str | None) -> str:
    """Create a project, blank or as a copy, unless one with this name exists."""
    name = name.strip()
    if not name:
        raise ValueError("name must not be empty.")
    project_id = _run_script(_CREATE, title="Create Overleaf project", name=name, source=copy_from)
    return (
        f"Created '{name}' with project_id {project_id}, at "
        f"https://www.overleaf.com/project/{project_id}"
    )


def label_version(project_id: str, label: str) -> str:
    """Label a project's current version in its history."""
    label = label.strip()
    if not label:
        raise ValueError("label must not be empty.")
    version = _run_script(_LABEL, title="Label Overleaf version", project=project_id, label=label)
    return f"Version {version}, the current one, is labelled '{label}'."


def compile_project(project_id: str) -> str:
    """Compile a project on Overleaf and describe the outcome."""
    result = _run_script(_COMPILE, title="Compile on Overleaf", project=project_id)
    return describe_compile(**result)


def describe_compile(status: str, log: str, bibliography: str = "", folder: str = "") -> str:
    """Sum up a compile: whether there is a PDF, then the errors and the warnings.

    folder is the main file's. LaTeX names files from there; we name them from the project's root.
    """
    errors, warnings = _read_log(log, folder)
    errors += _read_bibliography_log(bibliography, folder)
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


def _from_root(path: str, folder: str) -> str:
    if path.startswith("/compile/"):
        return path.removeprefix("/compile/")
    return path if path.startswith("/") else posixpath.normpath(posixpath.join(folder, path))


def _read_log(log: str, folder: str) -> tuple[list[str], list[str]]:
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
        file = _from_root(open_files[-1], folder) if open_files else ""
        # "! message", or "file:line: message" when the project asks TeX for that form.
        if error := re.match(r"(?:!|(\S+\.\w+):(\d+):) +(.+)", line):
            place = f"{_from_root(error[1], folder)}:{error[2]}" if error[1] else file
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


def _read_bibliography_log(log: str, folder: str) -> list[str]:
    """Read the errors BibTeX and Biber found in .bib files; LaTeX's own log omits them."""
    errors = re.findall(r"^.*\bERROR - (.*)$", log, re.MULTILINE)
    for text, line, file in re.findall(
        r"^(?:(.+)\n?)?---line (\d+) of file (\S+)", log, re.MULTILINE
    ):
        errors.append(f"{_from_root(file, folder)}:{line}: {text.strip()}")
    return errors
