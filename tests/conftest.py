from twitch_qa.pytest_fixtures import chrome, framework_config, framework_run


def pytest_addoption(parser):
    parser.addoption("--live-wap", action="store_true", help="Enable the live Twitch WAP-001 scenario.")
