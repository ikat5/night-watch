"""Live LLM goldens (pytest -m live). Needs LLM_API_KEY in the environment or .env."""
import asyncio
import json
import os
from pathlib import Path

import pytest

from app import compiler

GOLDENS = json.loads((Path(__file__).parent / "goldens" / "paraphrases.json").read_text(encoding="utf-8"))


def _strip(c):
    """Comparable form: UNDEFINED facts compare by prefix only; helper keys dropped."""
    if isinstance(c, dict):
        if "fact" in c:
            f = "UNDEFINED" if c["fact"].startswith("UNDEFINED:") else c["fact"]
            return {"fact": f, "op": c["op"], "value": c.get("value")}
        return {k: _strip(v) for k, v in c.items()}
    if isinstance(c, list):
        return [_strip(x) for x in c]
    return c


@pytest.mark.live
def test_goldens_live():
    if os.environ.get("LLM_DISABLE") == "1":
        os.environ.pop("LLM_DISABLE")
    from app.main import _load_dotenv
    _load_dotenv()
    if not os.environ.get("LLM_API_KEY"):
        pytest.skip("no LLM_API_KEY")

    async def go():
        for t in GOLDENS:
            compiler._cache.pop(t, None)
        loop = asyncio.get_running_loop()
        return await asyncio.gather(*(compiler.compile_text(t, loop.time() + 6) for t in GOLDENS),
                                    return_exceptions=True)
    results = asyncio.run(go())
    bad = []
    for (text, want), got in zip(GOLDENS.items(), results):
        if isinstance(got, BaseException) or _strip(got) != _strip(want):
            bad.append((text[:70], got if isinstance(got, BaseException) else json.dumps(got, ensure_ascii=False)))
    for b in bad:
        print("MISS", *b)
    assert len(bad) <= 1, f"{len(bad)}/{len(GOLDENS)} goldens missed"
