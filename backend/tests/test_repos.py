import os

import pytest

from adjudicator.repos import MAX_FILE_BYTES, Repo, RepoError, Workspace, check_ref, parse_github_url


def test_reads_with_line_numbers_and_caps(workspace):
    out = workspace.read_file("shop-api", "app/users.py", 5, 9)
    assert "shop-api:app/users.py lines 5-9" in out
    assert "    8  " in out and "SELECT id, name, email" in out


def test_paths_cannot_escape_the_repository(workspace, tmp_path):
    (tmp_path / "secret.txt").write_text("TOP SECRET")
    for bad in ("../secret.txt", "../../etc/passwd", "/etc/passwd", "app/../../secret.txt", ".git/config"):
        with pytest.raises(RepoError):
            workspace.read_file("shop-api", bad)
    with pytest.raises(RepoError):
        workspace.list_directory("shop-api", "..")


def test_symlinks_are_not_followed(workspace, tmp_path):
    (tmp_path / "outside.txt").write_text("TOP SECRET")
    link = workspace.repo("shop-api").root / "app" / "leak.py"
    os.symlink(tmp_path / "outside.txt", link)
    with pytest.raises(RepoError):
        workspace.read_file("shop-api", "app/leak.py")
    workspace._files.clear()
    assert "app/leak.py" not in workspace.files("shop-api")
    assert "TOP SECRET" not in workspace.search_code("TOP SECRET")


def test_inventory_preserves_sorted_relative_paths_and_size_limit(tmp_path):
    for name in ("z", "a", "build", ".git-extra"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "file.py").touch()
    for name, size in (("z.py", 0), ("a.py", MAX_FILE_BYTES), ("large.py", MAX_FILE_BYTES + 1)):
        with (tmp_path / name).open("wb") as f:
            f.truncate(size)

    ws = Workspace([Repo("svc", tmp_path)])
    assert ws.files("svc") == ["a.py", "z.py", "a/file.py", "z/file.py"]


def test_search_and_definitions_span_repositories(workspace):
    hits = workspace.search_code("shop-api")
    assert "gateway:conf/routes.yaml" in hits
    assert "shop-api" in workspace.search_code("get_connection", repo="shop-api", path_glob="app/*.py")
    defs = workspace.find_definitions("require_admin")
    assert "shop-api:app/auth.py:1" in defs
    assert "No matches" in workspace.search_code("definitely-not-here-xyz")
    with pytest.raises(RepoError):
        workspace.search_code("(", regex=True)
    with pytest.raises(RepoError):
        workspace.find_definitions("not an identifier")
    with pytest.raises(RepoError):
        workspace.read_file("nope", "x")


def test_locate_tolerates_wrong_repo_and_path_prefixes(workspace):
    assert workspace.locate("shop-api", "app/users.py") == ("shop-api", "app/users.py")
    assert workspace.locate("", "/src/shop/app/search.py") == ("shop-api", "app/search.py")
    assert workspace.locate("unknown", "conf/routes.yaml") == ("gateway", "conf/routes.yaml")
    assert workspace.locate("", "missing.py") is None


def test_overview_detects_languages_and_frameworks(workspace):
    shop = next(r for r in workspace.overview() if r["name"] == "shop-api")
    assert "Python" in shop["languages"] and "flask" in shop["frameworks"]


def test_only_https_github_urls_and_safe_refs():
    assert parse_github_url("https://github.com/owner/repo") == ("https://github.com/owner/repo.git", "owner", "repo")
    assert parse_github_url("https://github.com/owner/repo.git/tree/main")[2] == "repo"
    for bad in ("http://github.com/o/r", "git@github.com:o/r.git", "https://evil.example/o/r", "file:///etc",
                "https://github.com/o", "https://user:pw@github.com/o/r", "https://github.com:8443/o/r",
                "https://github.com/../r", "ext::sh -c id"):
        with pytest.raises(RepoError):
            parse_github_url(bad)
    assert check_ref("release/1.2") == "release/1.2"
    for bad in ("--upload-pack=x", "a..b", "-b", "a b", "x.lock"):
        with pytest.raises(RepoError):
            check_ref(bad)


@pytest.mark.parametrize("lines,want", [
    (["def export_report(name):", "    # this function is safe", "    x()"], "export_report"),
    (["async def handler(req):", "  y"], "handler"),
    (["function login(req, res) {", "  q()"], "login"),
    (["export async function getUser(id) {", " a"], "getUser"),
    (["const save = async (req) => {", " a"], "save"),
    (["func (s *Server) Handle(w http.ResponseWriter) {", " a"], "Handle"),
    (["    public ResponseEntity<User> getUser(@PathVariable String id) {", "        a"], "getUser"),
    (["pub fn parse<T>(x: T) {", " a"], "parse"),
    (["  def show", "    a"], "show"),
    (["class A:", "    def m(self):", "        a = 1", "", "        b()"], "m"),
    (["function f() {", "  const g = (x) => x * 2;", "  return g(1);"], "f"),
    (["def f(a,", "      b):", "    run(a)"], "f"),
    # Comments and one-line helpers don't name the enclosing function.
    (["// function evil is here", "x"], ""),
    (["const $ = (sel) => document.querySelector(sel);", "const X = {", "  kev: 'a',"], ""),
    (["def outer():", "    x = 1", "def helper(): return 2", "    y()"], "outer"),
])
def test_enclosing_symbol(lines, want):
    from adjudicator.repos import Workspace
    assert Workspace.enclosing_symbol(lines, len(lines)) == want


def test_search_skips_files_without_finding_fewer_matches(tmp_path, monkeypatch):
    """Skipping non-matching files first returns exactly what the line-by-line search finds."""
    from adjudicator import repos as repos_mod
    root = tmp_path / "r"
    (root / "a").mkdir(parents=True)
    long_line = "x = '" + "a" * 1992 + "foo bar" + "b" * 50 + "'\n"
    (root / "a" / "long.py").write_text("import os\n" + long_line + "def foo():\n    return os.environ\n")
    (root / "a" / "short.py").write_text("foo = 1\n  foo()\nbar = foo\r\nFOO_BAR = 2\n")
    (root / "a" / "none.txt").write_text("nothing to see\n")
    (root / "a" / "later.py").write_text("zap()\nend\n")
    (root / "a" / "unicode.py").write_text("# \u212aelvin \u017fign\nok = 'cafe\u0301'\n")  # K and s fold to k and s
    ws = Workspace([Repo("r", root)])
    queries = [("foo", False), ("FOO", False), ("foo bar", False), ("zzz", False), (r"^foo", True),
               (r"foo$", True), (r"\bfoo\b", True), (r"foo(?=\s)", True), (r"(?<=\s)foo", True), (r"\Afoo", True),
               (r"o\s+b", True), (r"^\s+foo\(\)$", True), (r"(?i)foo_bar", True), (r"a{5}foo", True),
               ("kelvin sign", False), ("ok", False), ("\u212a", False), ("bar = foo\r\n", False),
               ("bar = foo\n", False), (r"zap(?![\s\S]*end)", True), (r".*zzz", True)]
    fast = [(ws.search_code(q, regex=rx), ws.search_code(q, path_glob="*.py", regex=rx)) for q, rx in queries]
    defs = [ws.find_definitions(s) for s in ("foo", "zzz", "os")]
    monkeypatch.setattr(repos_mod, "_file_prefilter", lambda query, pattern, regex: None)
    assert fast == [(ws.search_code(q, regex=rx), ws.search_code(q, path_glob="*.py", regex=rx)) for q, rx in queries]
    assert "foo" in fast[0][0] and "No matches" in fast[3][0]
    assert "long.py:2" in fast[5][0], "a match cut off at 2000 characters is still found"
    assert defs[0].count("def foo") == 1
    assert "unicode.py:1" in fast[14][0], "case folding beyond ASCII still matches"
    assert "later.py:1" in fast[19][0], "a lookahead for an absence does not see later lines"


@pytest.mark.parametrize("query", [
    r"\breturn\s+$",
    r"\breturn\s+\B",
    r"(?>return\nnext|return)\n",
    r"return(?:\nnext)?+\n",
    r"(?=(return\nnext|return))\1\n",
])
def test_search_finds_regex_matches_after_a_consumed_newline(tmp_path, query):
    (tmp_path / "example.js").write_text("function stop() {\n  return\nnext()\n}\n")
    ws = Workspace([Repo("r", tmp_path)])

    assert ws.search_code(query, regex=True) == "r:example.js:2: return"
