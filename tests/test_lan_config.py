"""LAN modu: varsayilan kapali; acilirsa TLS + kimlik dogrulama + belirli IP zorunlu."""
import pytest

from app.config import Config, ConfigError


@pytest.fixture
def tls(tmp_path):
    c, k = tmp_path / "c.pem", tmp_path / "k.pem"
    c.write_text("x"); k.write_text("x")
    return c, k


def test_lan_off_by_default():
    c = Config()
    assert c.lan_mode is False and c.host == "127.0.0.1" and c.auth_required is True and not c.tls_enabled
    assert c.trusted_hosts == ("127.0.0.1", "localhost", "[::1]")


def test_non_loopback_host_requires_lan_mode():
    with pytest.raises(ConfigError, match="LAN"):
        Config(host="192.168.1.20")


def test_lan_mode_requires_tls(tmp_path):
    with pytest.raises(ConfigError, match="HTTP"):
        Config(host="192.168.1.20", lan_mode=True)


def test_lan_mode_rejects_wildcard_and_hostnames(tls):
    c, k = tls
    for bad in ("0.0.0.0", "::", "benim-pc.local"):
        with pytest.raises(ConfigError):
            Config(host=bad, lan_mode=True, tls_cert=c, tls_key=k)


def test_lan_mode_valid_and_trusted_hosts(tls):
    c, k = tls
    cfg = Config(host="192.168.1.20", lan_mode=True, tls_cert=c, tls_key=k, allowed_hosts=("vg.local",))
    assert cfg.tls_enabled and "192.168.1.20" in cfg.trusted_hosts and "vg.local" in cfg.trusted_hosts


def test_lan_mode_with_loopback_host_is_error(tls):
    c, k = tls
    with pytest.raises(ConfigError):
        Config(host="127.0.0.1", lan_mode=True, tls_cert=c, tls_key=k)


def test_tls_files_must_exist_and_pair(tmp_path, tls):
    c, k = tls
    with pytest.raises(ConfigError):
        Config(tls_cert=c)  # anahtar yok
    with pytest.raises(ConfigError):
        Config(tls_cert=tmp_path / "yok.pem", tls_key=tmp_path / "yok.key")


def test_lan_requires_auth(tls):
    c, k = tls
    with pytest.raises(ConfigError, match="kimlik"):
        Config(host="192.168.1.20", lan_mode=True, tls_cert=c, tls_key=k, auth_required=False)


def test_env_parsing(tls):
    c, k = tls
    cfg = Config.from_env({"VG_HOST": "192.168.1.20", "VG_LAN_MODE": "1", "VG_TLS_CERT": str(c), "VG_TLS_KEY": str(k),
                           "VG_ALLOWED_HOSTS": "a.local, b.local", "VG_SESSION_IDLE_MINUTES": "30"})
    assert cfg.lan_mode and cfg.allowed_hosts == ("a.local", "b.local") and cfg.session_idle_minutes == 30
    with pytest.raises(ConfigError):
        Config.from_env({"VG_LAN_MODE": "1"})  # loopback + lan_mode
