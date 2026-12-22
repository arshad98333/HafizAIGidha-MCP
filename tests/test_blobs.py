import pytest

from ghidha_mcp.adapters import blobs


@pytest.mark.parametrize("saved_by_other", [True, False])
async def test_windows_refusing_a_second_save_of_the_same_page(tmp_path, monkeypatch, saved_by_other) -> None:
    def refuse(tmp, path) -> None:
        if saved_by_other:
            path.write_bytes(tmp.read_bytes())
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(blobs.os, "replace", refuse)
    store = blobs.LocalBlobStore(tmp_path)
    if saved_by_other:
        assert await store.get(await store.put("page")) == "page"
    else:  # a save that really failed is never reported as done
        with pytest.raises(PermissionError):
            await store.put("page")
    assert not list(tmp_path.rglob("*.tmp"))
