from astrbot_plugin_link_guard.link_guard import neutralize_links


def test_masks_http_and_https_urls() -> None:
    assert neutralize_links("https://example.com/a.b?q=x.y") == (
        "hxxps://example[.]com/a[.]b?q=x[.]y"
    )
    assert neutralize_links("http://127.0.0.1:8080/path") == "hxxp://127[.]0[.]0[.]1:8080/path"


def test_masks_bare_domains_and_www_hosts() -> None:
    assert neutralize_links("访问 example.com 或 www.example.cn/path") == (
        "访问 example[.]com 或 www[.]example[.]cn/path"
    )
    assert neutralize_links("站点：示例.中国") == "站点：示例[.]中国"


def test_masks_markdown_and_email_targets() -> None:
    assert neutralize_links("[文档](https://docs.example.com/start)") == (
        "[文档](hxxps://docs[.]example[.]com/start)"
    )
    assert neutralize_links("联系 team@example.com") == "联系 team[at]example[.]com"


def test_masks_other_uri_schemes() -> None:
    assert neutralize_links("ftp://files.example.com/a") == "ftp[:]//files[.]example[.]com/a"
    assert neutralize_links("mailto:team@example.com") == "mailto[:]team[at]example[.]com"


def test_leaves_non_links_unchanged() -> None:
    text = "普通文本、3.14、QQ 12345 和 @成员"
    assert neutralize_links(text) == text


def test_is_idempotent_for_previously_neutralized_text() -> None:
    text = "hxxps://example[.]com/a[.]b 和 ftp[:]//files[.]example[.]org"
    assert neutralize_links(text) == text
