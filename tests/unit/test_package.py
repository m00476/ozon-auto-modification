def test_package_exposes_version() -> None:
    import ozon_repair

    assert ozon_repair.__version__ == "0.1.0"
