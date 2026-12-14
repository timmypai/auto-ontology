# Temporary branch protection check

Do not merge this pull request. It tests the rules that protect `main`.

This commit adds only this note to `897efab8e2a26101ea2edded3e81117c302cb7fa`. The normal `ao-pr` job must pass. A reviewer other than the author decides whether to approve this revision after reviewing the full diff against `main`.

If the reviewer approves, the next commit will move `tests/test_install_contract.py` outside discovery on this branch only. The existing `ao-pr` job must fail for missing coverage. GitHub should dismiss the earlier approval. The test ends by closing this pull request without merging it.
