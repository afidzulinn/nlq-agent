from app.config import Settings


def test_blank_api_key_disables_authentication():
    assert Settings(api_key="").api_key is None


def test_api_key_is_kept_when_set():
    assert Settings(api_key="secret").api_key == "secret"


def test_single_database_url_is_named_after_its_database(monkeypatch):
    monkeypatch.delenv("DATASETS", raising=False)
    settings = Settings(_env_file=None, database_url="postgresql://u:p@host:5432/chinook")
    assert settings.dataset_urls() == {"chinook": "postgresql://u:p@host:5432/chinook"}


def test_datasets_keep_their_order(monkeypatch):
    monkeypatch.setenv("DATASETS", '{"financial":"postgresql://a/financial","chinook":"postgresql://a/chinook"}')
    settings = Settings(_env_file=None)
    assert list(settings.dataset_urls()) == ["financial", "chinook"]
