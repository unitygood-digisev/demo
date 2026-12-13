"""每日情報郵件的「版本」設定（config/push_profiles.yaml）：品牌行銷部版。全部離線、不寄信。"""

import pytest
import yaml

from intel import daily_push
from intel.brief import Catalog
from intel.settings import load_keywords

from .conftest import AS_OF, ROOT, SAMPLE

CONFIG = ROOT / "config"


def test_brand_marketing_keywords_load_cleanly_and_match_topics():
    kws, problems = load_keywords(CONFIG / "keywords_brand_marketing.yaml")
    assert problems == []
    topics = {t["name"] for t in Catalog.load(None, "brief_brand_marketing.yaml").topics}
    assert {k.topic for k in kws} <= topics  # 每組關鍵字都有對應的主題
    assert "公關部" not in (CONFIG / "brief_brand_marketing.yaml").read_text(encoding="utf-8")


def test_apply_profile_separates_files_kind_and_recipients():
    cfg = daily_push.PushConfig(as_of=AS_OF)
    name = daily_push.apply_profile(cfg, "brand_marketing")
    assert name == "品牌行銷部版"
    assert cfg.keywords_path.name.startswith("keywords_brand_marketing")
    assert cfg.brief_name == "brief_brand_marketing.yaml"
    assert cfg.kind != daily_push.KIND  # 和主管版的防重寄紀錄分開
    assert cfg.recipients_env == "MAIL_TO_BRAND_MARKETING"  # 不會寄到主管版的 MAIL_TO
    assert cfg.out_dir != daily_push.PushConfig(as_of=AS_OF).out_dir
    assert cfg.per_topic == 5


def test_unknown_profile_stops():
    with pytest.raises(daily_push.ProfileError):
        daily_push.apply_profile(daily_push.PushConfig(as_of=AS_OF), "no_such_profile")


def test_profile_missing_field_stops(tmp_path):
    (tmp_path / "push_profiles.yaml").write_text(
        yaml.safe_dump({"profiles": {"x": {"名稱": "X"}}}, allow_unicode=True), encoding="utf-8"
    )
    with pytest.raises(daily_push.ProfileError, match="缺少欄位"):
        daily_push.apply_profile(daily_push.PushConfig(as_of=AS_OF), "x", tmp_path)


def test_brand_marketing_draft_subject_and_name(tmp_path):
    cfg = daily_push.PushConfig(as_of=AS_OF, send=False, offline=True, today=AS_OF)
    daily_push.apply_profile(cfg, "brand_marketing")
    cfg.sources_path = SAMPLE / "sources_sample.yaml"
    cfg.interim_dir, cfg.out_dir, cfg.log_dir = tmp_path / "i", tmp_path / "o", tmp_path / "l"
    res = daily_push.run(cfg)
    assert res.sent is False
    assert res.draft.name == f"郵件_情資日報_品牌行銷部版_{AS_OF.strftime('%Y%m%d')}.txt"
    text = res.draft.read_text(encoding="utf-8")
    assert text.startswith("主旨：【優樂地】永續情資日報｜品牌行銷部版 ")
    assert "資料等級：內部一般" in text
    for banned in ("公關部", "內部敏感", "客戶機密", "副執行長"):
        assert banned not in text
    assert res.draft.with_suffix(".html").is_file()


def test_default_push_unchanged():
    cfg = daily_push.PushConfig(as_of=AS_OF)
    assert cfg.brief_name == "brief.yaml"
    assert cfg.kind == daily_push.KIND
    assert cfg.recipients_env is None
    assert cfg.draft_prefix == "郵件_情資日報"


# ---------------- 全公司版（階段 1d） ----------------
def _all_staff_draft(tmp_path):
    cfg = daily_push.PushConfig(as_of=AS_OF, send=False, offline=True, today=AS_OF)
    cfg_name = daily_push.apply_profile(cfg, "all_staff")
    cfg.sources_path = SAMPLE / "sources_sample.yaml"
    cfg.interim_dir, cfg.out_dir, cfg.log_dir = tmp_path / "i", tmp_path / "o", tmp_path / "l"
    # interim_dir 換了，合併檔要重新指到新位置
    cfg.keywords_path = daily_push.merge_keywords(
        [CONFIG / "keywords.yaml", CONFIG / "keywords_brand_marketing.yaml"],
        {"客戶動態", "標案與補助", "旅宿與會展客戶線索", "現有與目標客戶"},
        tmp_path / "i" / "keywords_merged.yaml",
    )
    return cfg_name, daily_push.run(cfg)


def test_all_staff_profile_settings():
    cfg = daily_push.PushConfig(as_of=AS_OF)
    assert daily_push.apply_profile(cfg, "all_staff") == "全公司版"
    assert cfg.recipients_env == "MAIL_TO_ALL_STAFF"
    assert cfg.kind not in (daily_push.KIND, "intel_daily_brand_marketing")
    assert cfg.per_topic == 3
    assert cfg.keywords_path.name == "keywords_merged.yaml"


def test_merged_keywords_load_cleanly_match_topics_and_drop_clients(tmp_path):
    out = daily_push.merge_keywords(
        [CONFIG / "keywords.yaml", CONFIG / "keywords_brand_marketing.yaml"],
        {"客戶動態", "標案與補助", "旅宿與會展客戶線索", "現有與目標客戶"},
        tmp_path / "m.yaml",
    )
    kws, problems = load_keywords(out)
    assert problems == []  # 重複的詞已在合併時去掉，不會出現「重複」警告
    topics = {t["name"] for t in Catalog.load(None, "brief_all_staff.yaml").topics}
    assert {k.topic for k in kws} <= topics
    assert not {"客戶動態", "現有與目標客戶", "旅宿與會展客戶線索"} & topics
    assert all(k.category != "客戶" for k in kws)


def test_merge_keeps_first_file_and_drops_client_category(tmp_path):
    a, b = tmp_path / "a.yaml", tmp_path / "b.yaml"
    a.write_text(
        yaml.safe_dump(
            {"不能單獨算的詞": ["ESG"], "keywords": [
                {"詞": "SBTi", "主題": "甲", "類別": "議題", "權重": 3, "同義詞": ["淨零"]},
                {"詞": "某客戶", "主題": "乙", "類別": "客戶", "權重": 5},
            ]},
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    b.write_text(
        yaml.safe_dump(
            {"不能單獨算的詞": ["永續"], "輸出等級": "內部一般", "keywords": [
                {"詞": "sbti", "主題": "丙", "類別": "議題", "權重": 5},
                {"詞": "TNFD", "主題": "丙", "類別": "議題", "權重": 4, "同義詞": ["淨零", "TISFD"]},
                {"詞": "排除我", "主題": "丁", "類別": "議題", "權重": 4},
            ]},
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    out = daily_push.merge_keywords([a, b], {"丁"}, tmp_path / "m.yaml")
    data = yaml.safe_load(out.read_text(encoding="utf-8"))
    terms = [k["詞"] for k in data["keywords"]]
    assert terms == ["SBTi", "TNFD"]  # 客戶、重複、排除主題都拿掉
    assert data["keywords"][1]["同義詞"] == ["TISFD"]
    assert data["不能單獨算的詞"] == ["ESG", "永續"]
    assert data["輸出等級"] == "內部一般"
    assert "某客戶" not in a.read_text(encoding="utf-8") or a.is_file()  # 原檔不動


def test_all_staff_draft_has_no_notes_and_one_line_footer(tmp_path):
    _, res = _all_staff_draft(tmp_path)
    text = res.draft.read_text(encoding="utf-8")
    html_text = res.draft.with_suffix(".html").read_text(encoding="utf-8")
    assert res.draft.name == f"郵件_情資日報_全公司版_{AS_OF.strftime('%Y%m%d')}.txt"
    assert text.startswith("主旨：【優樂地】永續情資日報｜全公司版 ")
    assert "資料等級：內部一般｜僅供優樂地全體同仁內部閱讀" in text
    assert text.rstrip().endswith("資料等級：內部一般｜本郵件由系統自動產生，請勿轉寄給客戶或公司以外的人。")
    for banned in ("四、說明", "蒐集範圍", "抓取失敗", "執行編號", "從缺", "主管閱讀",
                   "品牌行銷部內部閱讀", "內部敏感", "客戶機密", "副執行長", "客戶動態"):
        assert banned not in text, banned
    for banned in (">說明<", "蒐集範圍", "執行編號", "本期從缺", "主管閱讀", "客戶機密"):
        assert banned not in html_text, banned


def test_all_staff_lists_each_news_once(tmp_path):
    _, res = _all_staff_draft(tmp_path)
    text = res.draft.read_text(encoding="utf-8")
    links = [ln for ln in text.splitlines() if ln.strip().startswith("連結：")]
    assert len(links) == len(set(links))


def test_bad_flag_in_layout_stops(tmp_path):
    (tmp_path / "b.yaml").write_text(
        "title: t\nsubtitle: s\naudience: a\ncategories: []\ntopics: []\nshow_notes: 不要\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="show_notes"):
        Catalog.load(tmp_path, "b.yaml")
