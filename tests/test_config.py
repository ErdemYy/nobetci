import pytest

from app.config import Config, ConfigError


def test_defaults():
    c = Config()
    assert (c.host, c.port, c.camera_index) == ("127.0.0.1", 5000, 0)
    assert c.conf_threshold == 0.50 and c.photo_cooldown == 15 and (c.frame_width, c.frame_height) == (640, 480)


def test_from_env_overrides():
    c = Config.from_env({"VG_CAMERA_INDEX": "2", "VG_CONF_THRESHOLD": "0.6", "VG_PHOTO_COOLDOWN": "5"})
    assert c.camera_index == 2 and c.conf_threshold == 0.6 and c.photo_cooldown == 5


@pytest.mark.parametrize("env", [
    {"VG_CAMERA_INDEX": "-1"}, {"VG_CONF_THRESHOLD": "0"}, {"VG_CONF_THRESHOLD": "1.5"},
    {"VG_PHOTO_COOLDOWN": "-1"}, {"VG_IMGSZ": "100"}, {"VG_DEVICE": "tpu"}, {"VG_PORT": "abc"},
    {"VG_PORT": "70000"}, {"VG_FRAME_WIDTH": "10"},
])
def test_invalid_values_rejected(env):
    with pytest.raises(ConfigError):
        Config.from_env(env)


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.20", "example.com"])
def test_non_loopback_host_rejected(host):
    with pytest.raises(ConfigError):
        Config(host=host)


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_loopback_hosts_ok(host):
    assert Config(host=host).host == host
