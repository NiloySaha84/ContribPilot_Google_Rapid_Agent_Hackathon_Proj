"""Make sure README/CONTRIBUTING get pulled before random src files."""

from app.project_context import _sort_file_paths


def test_sort_file_paths_prioritizes_readme_and_contributing():
    paths = [
        "src/main.py",
        "CONTRIBUTING.md",
        "README.md",
        "docs/guide.md",
    ]
    sorted_paths = _sort_file_paths(paths)
    assert sorted_paths[0] == "README.md"
    assert sorted_paths[1] == "CONTRIBUTING.md"
    assert sorted_paths[2] == "docs/guide.md"
