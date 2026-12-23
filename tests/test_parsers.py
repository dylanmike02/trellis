import pytest

from trellis.code import parse_code
from trellis.markdown import parse_markdown


def links(p):
    return [(ln.target, ln.anchor, ln.line) for ln in p.links]


def test_wiki_links():
    p = parse_markdown("a.md", "[[A]] [[B|b]] ![[C#H]]\n[[D#H#Sub|x]] [[#Here]] | [[E\\|e]] |\n[[ ]] [[]]")
    assert links(p) == [("A", "", 1), ("B", "", 1), ("C", "H", 1), ("D", "Sub", 2), ("", "Here", 2), ("E", "", 2)]


def test_code_and_comments_hide_links_tags_and_headings():
    p = parse_markdown("a.md", "`[[no]] #no` ``a ` [[no]]``\n```sh\n# no\n[[no]] #no\n~~~\n```\n<!-- [[no]]\n# no -->\n~~~\n#no\n~~~\n[[yes]] #yes")
    assert links(p) == [("yes", "", 12)]
    assert p.tags == ["yes"]
    assert p.symbols == []


def test_unclosed_fence_runs_to_end():
    assert parse_markdown("a.md", "```\n[[no]]\n").links == []


def test_markdown_links_are_relative_and_external_ones_skipped():
    p = parse_markdown("x/a.md", "[a](b.md) [b](../c%20d.md#h 'T') [c](https://e.org/[[x) [d](mailto:a@b) [e](/r.md) "
                                 "[f](#sec) [g](<sp ace.md>) [h](dir/) [i](f_(1).md) [j](//cdn/x.md)")
    assert [(t, a) for t, a, _ in links(p)] == [
        ("x/b.md", ""), ("c d.md", "h"), ("r.md", ""), ("", "sec"), ("x/sp ace.md", ""), ("x/f_(1).md", "")]


def test_tags():
    p = parse_markdown("a.md", "---\ntags: [One, 'two/Sub']\ntag: three\n---\n#four #123 a#no http://x/#no &#39; \\#no (#five) [[N#no]] #ünï")
    assert p.tags == ["five", "four", "one", "three", "two/sub", "ünï"]
    assert parse_markdown("a.md", "---\ntags: a, b c\n---").tags == ["a", "b", "c"]


def test_frontmatter():
    p = parse_markdown("a.md", "---\ntitle: T\naliases: X\ndate: 2024-01-02\nrel: '[[Other]]'\nn: .nan\n1: k\n---\nbody")
    assert (p.title, p.aliases, p.meta["date"], p.meta["1"]) == ("T", ["X"], "2024-01-02", "k")
    assert links(p) == [("Other", "", 5)]
    assert p.words == 1


@pytest.mark.parametrize("fm", ["a: [", "d: 2024-13-45", "- list", "a: *undefined", "\tx: 1", "!!python/object:os.x {}"])
def test_bad_frontmatter_is_a_warning_not_a_failure(fm):
    p = parse_markdown("a.md", f"---\n{fm}\n---\n[[L]]")
    assert p.meta == {} and p.warnings and links(p) == [("L", "", 4)]


def test_dashes_without_closing_are_not_frontmatter():
    assert parse_markdown("a.md", "---\n[[L]]").meta == {}


def test_headings():
    p = parse_markdown("a.md", "# A `x_y` [[B|b]] #\n## Dup\n## Dup\nSetext\n===\n- item\n---\n#nospace\npara ^ref-1\n")
    assert [(s.name, s.line, s.level, s.slug) for s in p.symbols] == [
        ("A x_y b", 1, 1, "a-x_y-b"), ("Dup", 2, 2, "dup"), ("Dup", 3, 2, "dup-1"),
        ("Setext", 4, 1, "setext"), ("^ref-1", 9, 0, "^ref-1")]
    assert p.title == "A x_y b"


SOURCES = {
    "python": ('"""See [[Doc]]."""\nMAX = 1\nclass A:\n    def f(self):\n        "[[Inner]]"\n        x = [[1]]\nasync def g(): pass  # [[Note]]\n',
               ["MAX", "A", "A.f", "g"], ["Doc", "Inner", "Note"]),
    "javascript": ("// [[Doc]]\nexport default class A {\n  get(x) {\n    if (x) {\n    }\n    call(x, () => {\n    })\n  }\n}\n"
                   "/* function no() {} */\nconst s = `\nfunction no() {}\n`;\nexport const f = async (a) => a;\nfunction g() {}\n",
                   ["A", "A.get", "f", "g"], ["Doc"]),
    "typescript": ("interface I { a: string }\ntype T<X> = X[];\nexport enum E { A }\nnamespace N {\n  export function f(): void {}\n}\n",
                   ["I", "T", "E", "N", "N.f"], []),
    "rust": ("//! [[Doc]]\nstruct S<'a> { q: char }\nimpl<'a> Trait for S<'a> {\n    fn m(&self) { let c = '\"'; let d = '{'; }\n}\npub(crate) async fn f() {}\n"
             "mod t {\n    fn u() {}\n}\n", ["S", "S.m", "f", "t", "t.u"], ["Doc"]),
    "go": ("package x\n// [[Doc]]\ntype S struct {\n}\nfunc (s *S) M() {}\nfunc F[T any](x T) {}\n", ["S", "S.M", "F"], ["Doc"]),
    "java": ("public class A {\n  @Override\n  public int f(int a) {\n    return g(a);\n  }\n  interface B {\n    void h();\n  }\n}\n",
             ["A", "A.f", "A.B", "A.B.h"], []),
    "c": ("#define N 1\n[[nodiscard]] int x;\nstruct s {\n  int a;\n};\nstatic int *f(int a)\n{\n  g(a);\n  return h(a);\n}\nint proto(int);\n",
          ["N", "s", "f"], []),
    "cpp": ("namespace n {\nclass A : B {\n};\n}\nvoid A::go(int x) {\n}\n", ["n", "n.A", "A::go"], []),
    "ruby": ("# [[Doc]]\nmodule M\n  class C\n    def ok?\n    end\n  end\nend\n", ["M", "C", "ok?"], ["Doc"]),
    "shell": ("f() {\n  [[ -f x ]] && echo \"# [[no]]\" ${x#y}\n}\nfunction g {\n  :\n} # [[Doc]]\n", ["f", "g"], ["Doc"]),
}


@pytest.mark.parametrize("lang", SOURCES)
def test_code_symbols_and_comment_links(lang):
    text, symbols, targets = SOURCES[lang]
    p = parse_code("x", text, lang)
    assert [s.qualname for s in p.symbols] == symbols
    assert [ln.target for ln in p.links] == targets


def test_invalid_python_still_yields_links():
    p = parse_code("x.py", "def f(:\n# [[Doc]]\n", "python")
    assert p.warnings and [ln.target for ln in p.links] == ["Doc"]


def test_context_is_centred_on_the_link_and_unmasked():
    long = "`code` " + "x " * 400 + "see [[Far]] here" + " y" * 400
    ctx = parse_markdown("a.md", "[[Near]] `kept`\n" + long).links
    assert ctx[0].context == "[[Near]] `kept`"
    assert "[[Far]]" in ctx[1].context and ctx[1].context[0] == ctx[1].context[-1] == "…" and len(ctx[1].context) < 250
    assert parse_code("a.py", "f(1)  # [[N]]\n", "python").links[0].context == "f(1)  # [[N]]"
