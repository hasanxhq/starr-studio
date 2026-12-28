from starr_studio.kometa_files import BARE_MASK, mask_mapping, restore_masked_values


def test_mask_mapping_hides_nested_service_tokens():
    raw = {
        "sync_mode": "append",
        "plex": {"url": "http://plex:32400", "token": "plex-secret"},
        "radarr": {"url": "http://radarr:7878", "token": "radarr-secret"},
    }
    masked = mask_mapping(raw)
    assert masked["sync_mode"] == "append"
    assert masked["plex"]["url"] == "http://plex:32400"
    assert masked["plex"]["token"] == BARE_MASK
    assert masked["radarr"]["token"] == BARE_MASK
    assert "plex-secret" not in str(masked)
    assert "radarr-secret" not in str(masked)


def test_mask_mapping_hides_credentials_in_urls():
    raw = {"url": "http://user:secret-pass@host:32400/library?token=abc123"}
    masked = mask_mapping(raw)
    assert "secret-pass" not in masked["url"]
    assert "abc123" not in masked["url"]
    assert BARE_MASK in masked["url"]


def test_restore_masked_values_keeps_unchanged_secrets():
    current = {"plex": {"token": "plex-secret", "url": "http://plex:32400"}, "cache": False}
    sent = {"plex": {"token": BARE_MASK, "url": "http://plex:32400"}, "cache": True}
    restored = restore_masked_values(sent, current)
    assert restored["plex"]["token"] == "plex-secret"
    assert restored["cache"] is True


def test_restore_masked_values_accepts_a_new_secret():
    current = {"plex": {"token": "plex-secret"}}
    sent = {"plex": {"token": "brand-new"}}
    restored = restore_masked_values(sent, current)
    assert restored["plex"]["token"] == "brand-new"


def test_restore_masked_values_keeps_secrets_in_lists():
    current = {"urls": ["https://example.com/p.jpg?apikey=poster-secret"]}
    sent = mask_mapping(current)
    restored = restore_masked_values(sent, current)
    assert restored == current