"""ローカル運用設定（config/settings.yaml）の共通ローダーと解決ヘルパー。"""

from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from typing import Any
import yaml

BASE_DIR = Path(__file__).resolve().parents[2]
DEFAULT_SETTINGS_PATH = BASE_DIR / "config" / "settings.yaml"
LEGACY_UPLOAD_CONFIG_PATH = BASE_DIR / "config" / "upload_config.json"

DEFAULT_SETTINGS: dict[str, Any] = {
    "version": 1,
    "paths": {
        "data_dir": None,  # 未指定時はデフォルト config/（Warning 出力）
    },
    "discovery": {
        "mode": "default",
        "source": "youtube",  # "youtube" | "vtuberdiscovery" | "all"
        "search_sort": "both",  # "relevance" | "date" | "both"
        "check_channel_about": True,
        "fetch_external_guideline": False,
        "max_subscribers": 50000,
        "min_subscribers": 0,
        "max_video_count": None,
        "allow_unknown_subscribers": False,
        "require_strong_welcome": False,
        "max_inspect": 24,
        "workers": 6,
        "min_date": "",
        "extra_exclude_keywords": [],
    },
    "saturation": {
        "threshold": 10,
        "max_subscribers": None,  # 未指定時は discovery.max_subscribers を継承
        "min_subscribers": None,  # 未指定時は discovery.min_subscribers を継承
        "allow_unknown_subscribers": None,  # 未指定時は discovery.allow_unknown_subscribers を継承
    },
    "metadata": {
        "base_tags": ["Shorts", "VTuber切り抜き", "新人VTuber", "個人勢VTuber"],
        "base_hashtags": ["#新人VTuber", "#VTuber切り抜き", "#Shorts"],
        "max_tags_total_chars": 500,
        "max_description_hashtags": 8,
    },
    "contact": {
        "url": "",
        "notice_template": "※元配信者様・権利者様からの削除・修正のご依頼はこちら\n{contact_url}",
        "require_on_upload": True,
    },
    "notifications": {
        "notify_webhook_url": "",
        "alert_webhook_url": "",
    },
    "maintenance": {
        "yt_dlp": {
            "mode": "notify_only",  # "notify_only" | "auto_update"
            "notify_on_update": True,
            "verify_after_update": True,
        },
    },
}


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """辞書を再帰的にマージして新しい辞書を返す（override 側が優先）。"""
    merged = deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


def load_settings(path: Path | None = None) -> dict[str, Any]:
    """settings.yaml を読み込み、未定義項目をデフォルト値で補完して返す。"""
    target = path or DEFAULT_SETTINGS_PATH
    if not target.exists():
        return deepcopy(DEFAULT_SETTINGS)
    raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"設定ファイルのトップレベルはマッピングである必要があります: {target}")
    return deep_merge(DEFAULT_SETTINGS, raw)


def _pick(cli_val: Any, cfg_val: Any, default_val: Any) -> Any:
    """優先順位 CLI > settings.yaml > デフォルト で値を解決する。"""
    if cli_val is not None:
        return cli_val
    if cfg_val is not None:
        return cfg_val
    return default_val


def resolve_discovery_config(
    settings: dict[str, Any],
    *,
    mode: str | None = None,
    source: str | None = None,
    search_sort: str | None = None,
    check_channel_about: bool | None = None,
    fetch_external_guideline: bool | None = None,
    max_inspect: int | None = None,
    workers: int | None = None,
    max_subscribers: int | None = None,
    min_subscribers: int | None = None,
    max_video_count: int | None = None,
    allow_unknown_subscribers: bool | None = None,
    min_date: str | None = None,
    require_strong_welcome: bool | None = None,
) -> dict[str, Any]:
    """discover_candidates.py 用の実効設定を CLI > settings.yaml > デフォルト の順で解決する。"""
    cfg = settings.get("discovery") or {}
    defaults = DEFAULT_SETTINGS["discovery"]
    raw_extra = cfg.get("extra_exclude_keywords") or []
    extra_keywords = [str(k).strip() for k in raw_extra if str(k).strip()]
    resolved_sort = str(_pick(search_sort, cfg.get("search_sort"), defaults["search_sort"])).strip().lower()
    if resolved_sort not in {"relevance", "date", "both"}:
        resolved_sort = defaults["search_sort"]
    resolved_source = str(_pick(source, cfg.get("source"), defaults["source"])).strip().lower()
    if resolved_source not in {"youtube", "vtuberdiscovery", "all"}:
        resolved_source = defaults["source"]
    raw_max_vc = _pick(max_video_count, cfg.get("max_video_count"), defaults["max_video_count"])
    return {
        "mode": _pick(mode, cfg.get("mode"), defaults["mode"]),
        "source": resolved_source,
        "search_sort": resolved_sort,
        "check_channel_about": bool(
            _pick(check_channel_about, cfg.get("check_channel_about"), defaults["check_channel_about"])
        ),
        "fetch_external_guideline": bool(
            _pick(
                fetch_external_guideline,
                cfg.get("fetch_external_guideline"),
                defaults["fetch_external_guideline"],
            )
        ),
        "max_inspect": int(_pick(max_inspect, cfg.get("max_inspect"), defaults["max_inspect"])),
        "workers": int(_pick(workers, cfg.get("workers"), defaults["workers"])),
        "max_subscribers": int(_pick(max_subscribers, cfg.get("max_subscribers"), defaults["max_subscribers"])),
        "min_subscribers": int(_pick(min_subscribers, cfg.get("min_subscribers"), defaults["min_subscribers"])),
        "max_video_count": int(raw_max_vc) if raw_max_vc is not None else None,
        "allow_unknown_subscribers": bool(
            _pick(
                allow_unknown_subscribers,
                cfg.get("allow_unknown_subscribers"),
                defaults["allow_unknown_subscribers"],
            )
        ),
        "min_date": str(_pick(min_date, cfg.get("min_date"), defaults["min_date"])),
        "require_strong_welcome": bool(
            _pick(
                require_strong_welcome,
                cfg.get("require_strong_welcome"),
                defaults["require_strong_welcome"],
            )
        ),
        "extra_exclude_keywords": extra_keywords,
    }


def resolve_saturation_config(
    settings: dict[str, Any],
    *,
    threshold: int | None = None,
    max_subscribers: int | None = None,
    min_subscribers: int | None = None,
    allow_unknown_subscribers: bool | None = None,
) -> dict[str, Any]:
    """check_clip_saturation.py 用の実効設定を解決する（未指定の登録者数条件は discovery を継承）。"""
    disc_cfg = settings.get("discovery") or {}
    sat_cfg = settings.get("saturation") or {}
    disc_defaults = DEFAULT_SETTINGS["discovery"]
    sat_defaults = DEFAULT_SETTINGS["saturation"]

    inherited_max_subs = (
        sat_cfg.get("max_subscribers")
        if sat_cfg.get("max_subscribers") is not None
        else disc_cfg.get("max_subscribers")
    )
    inherited_min_subs = (
        sat_cfg.get("min_subscribers")
        if sat_cfg.get("min_subscribers") is not None
        else disc_cfg.get("min_subscribers")
    )
    inherited_allow_unknown = (
        sat_cfg.get("allow_unknown_subscribers")
        if sat_cfg.get("allow_unknown_subscribers") is not None
        else disc_cfg.get("allow_unknown_subscribers")
    )

    return {
        "threshold": int(_pick(threshold, sat_cfg.get("threshold"), sat_defaults["threshold"])),
        "max_subscribers": int(_pick(max_subscribers, inherited_max_subs, disc_defaults["max_subscribers"])),
        "min_subscribers": int(_pick(min_subscribers, inherited_min_subs, disc_defaults["min_subscribers"])),
        "allow_unknown_subscribers": bool(
            _pick(
                allow_unknown_subscribers,
                inherited_allow_unknown,
                disc_defaults["allow_unknown_subscribers"],
            )
        ),
    }


def matches_subscriber_bounds(
    subscribers: int | None,
    *,
    max_subscribers: int,
    min_subscribers: int = 0,
    allow_unknown_subscribers: bool = False,
) -> bool:
    """登録者数が設定された上限・下限（および非公開扱い）に収まるか判定する。"""
    if subscribers is None:
        return allow_unknown_subscribers
    if subscribers < min_subscribers:
        return False
    if subscribers > max_subscribers:
        return False
    return True


def resolve_metadata_config(settings: dict[str, Any]) -> dict[str, Any]:
    """metadata セクション（共通タグ・ハッシュタグ・上限値）を正規化して返す。"""
    cfg = settings.get("metadata") or {}
    defaults = DEFAULT_SETTINGS["metadata"]
    raw_base_tags = cfg.get("base_tags") if cfg.get("base_tags") is not None else defaults["base_tags"]
    raw_base_hashtags = (
        cfg.get("base_hashtags") if cfg.get("base_hashtags") is not None else defaults["base_hashtags"]
    )
    return {
        "base_tags": [str(t).strip() for t in raw_base_tags if str(t).strip()],
        "base_hashtags": [str(t).strip() for t in raw_base_hashtags if str(t).strip()],
        "max_tags_total_chars": int(
            _pick(None, cfg.get("max_tags_total_chars"), defaults["max_tags_total_chars"])
        ),
        "max_description_hashtags": int(
            _pick(None, cfg.get("max_description_hashtags"), defaults["max_description_hashtags"])
        ),
    }


def resolve_contact_config(settings: dict[str, Any]) -> dict[str, Any]:
    """外部向け通報先（contact セクション）を解決して返す。"""
    cfg = settings.get("contact") or {}
    defaults = DEFAULT_SETTINGS["contact"]
    env_url = os.environ.get("CONTACT_FORM_URL", "").strip()
    url = str(cfg.get("url") or "").strip() or env_url
    notice_template = str(cfg.get("notice_template") or defaults["notice_template"]).strip()
    require_on_upload = bool(
        _pick(None, cfg.get("require_on_upload"), defaults["require_on_upload"])
    )
    return {
        "url": url,
        "notice_template": notice_template,
        "require_on_upload": require_on_upload,
    }


def _read_legacy_upload_config(path: Path | None = None) -> dict[str, Any]:
    target = path or LEGACY_UPLOAD_CONFIG_PATH
    if not target.exists():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def resolve_notification_urls(
    settings: dict[str, Any],
    *,
    legacy_upload_config_path: Path | None = None,
    cli_notify_url: str | None = None,
    cli_alert_url: str | None = None,
) -> dict[str, str | None]:
    """通常通知先と異常アラート先の Webhook URL を解決する。

    優先順位:
      - notify_webhook_url: CLI > 環境変数 NOTIFY_WEBHOOK_URL > settings.yaml > legacy upload_config.json
      - alert_webhook_url : CLI > 環境変数 ALERT_WEBHOOK_URL > settings.yaml > legacy upload_config.json > notify_webhook_url
    """
    ncfg = settings.get("notifications") or {}
    legacy = _read_legacy_upload_config(legacy_upload_config_path)

    notify_candidates = [
        cli_notify_url,
        os.environ.get("NOTIFY_WEBHOOK_URL"),
        ncfg.get("notify_webhook_url"),
        legacy.get("notify_webhook_url"),
    ]
    notify_url = next((str(v).strip() for v in notify_candidates if v and str(v).strip()), None)

    alert_candidates = [
        cli_alert_url,
        os.environ.get("ALERT_WEBHOOK_URL"),
        ncfg.get("alert_webhook_url"),
        legacy.get("alert_webhook_url"),
        notify_url,
    ]
    alert_url = next((str(v).strip() for v in alert_candidates if v and str(v).strip()), None)

    return {
        "notify_webhook_url": notify_url,
        "alert_webhook_url": alert_url,
    }


def resolve_maintenance_config(
    settings: dict[str, Any],
    *,
    mode: str | None = None,
    notify_on_update: bool | None = None,
    verify_after_update: bool | None = None,
) -> dict[str, Any]:
    """maintenance.yt_dlp セクション（更新チェック／自動アップデート設定）を解決して返す。"""
    mcfg = settings.get("maintenance") or {}
    yt_cfg = mcfg.get("yt_dlp") or {}
    defaults = DEFAULT_SETTINGS["maintenance"]["yt_dlp"]

    resolved_mode = str(_pick(mode, yt_cfg.get("mode"), defaults["mode"])).strip().lower()
    if resolved_mode not in {"notify_only", "auto_update"}:
        resolved_mode = defaults["mode"]

    return {
        "mode": resolved_mode,
        "notify_on_update": bool(
            _pick(notify_on_update, yt_cfg.get("notify_on_update"), defaults["notify_on_update"])
        ),
        "verify_after_update": bool(
            _pick(verify_after_update, yt_cfg.get("verify_after_update"), defaults["verify_after_update"])
        ),
    }


def resolve_data_dir(
    settings: dict[str, Any] | None = None,
    *,
    data_dir: Path | str | None = None,
    warn_on_fallback: bool = True,
) -> Path:
    """データディレクトリを CLI --data-dir > settings.yaml (paths.data_dir) > config/ の順で解決する。

    未設定によるデフォルト config/ へのフォールバック時は、設定漏れ防止のため stderr へ Warning を出力する。
    """
    if data_dir is not None and str(data_dir).strip():
        return Path(str(data_dir).strip()).expanduser()

    cfg_paths = (settings or {}).get("paths") or {}
    cfg_data_dir = cfg_paths.get("data_dir")
    if cfg_data_dir is not None and str(cfg_data_dir).strip():
        p = Path(str(cfg_data_dir).strip()).expanduser()
        if not p.is_absolute():
            p = (BASE_DIR / p).resolve()
        return p

    if warn_on_fallback:
        print(
            "[Warning] paths.data_dir が未設定のためデフォルトの config/ を使用します。"
            "データハブ運用時は config/settings.yaml の paths.data_dir または --data-dir を指定してください。",
            file=sys.stderr,
        )
    return BASE_DIR / "config"


def resolve_data_paths(
    settings: dict[str, Any] | None = None,
    *,
    data_dir: Path | str | None = None,
    channels_path: Path | str | None = None,
    candidates_path: Path | str | None = None,
    default_channels_path: Path | None = None,
    default_candidates_path: Path | None = None,
    warn_on_fallback: bool = True,
) -> dict[str, Path]:
    """channels.yaml / candidates.yaml の実効パスを解決して返す。

    優先順位:
    1. CLI 明示パス（channels_path / candidates_path）
    2. CLI --data-dir
    3. settings.yaml の paths.data_dir
    4. デフォルト（config/、未設定フォールバック時は stderr へ Warning 出力）
    """
    explicit_ch = Path(str(channels_path).strip()).expanduser() if channels_path and str(channels_path).strip() else None
    explicit_cand = Path(str(candidates_path).strip()).expanduser() if candidates_path and str(candidates_path).strip() else None

    # 明示パスで両方指定済みの場合は data_dir 解決（および Warning）をスキップ
    if explicit_ch is not None and explicit_cand is not None:
        return {
            "channels_path": explicit_ch,
            "candidates_path": explicit_cand,
        }

    # CLI --data-dir または settings.yaml に設定があるか確認（空白のみは未設定扱い）
    cfg_data_dir = ((settings or {}).get("paths") or {}).get("data_dir")
    has_configured_dir = bool(
        (data_dir is not None and str(data_dir).strip())
        or (cfg_data_dir is not None and str(cfg_data_dir).strip())
    )

    if has_configured_dir:
        resolved_dir = resolve_data_dir(settings, data_dir=data_dir, warn_on_fallback=False)
        return {
            "channels_path": explicit_ch or (resolved_dir / "channels.yaml"),
            "candidates_path": explicit_cand or (resolved_dir / "candidates.yaml"),
        }

    # 未設定フォールバック（既存の monkeypatch 定数があればそちらを尊重）
    if warn_on_fallback:
        resolve_data_dir(settings, data_dir=None, warn_on_fallback=True)
    fallback_dir = BASE_DIR / "config"
    return {
        "channels_path": explicit_ch or default_channels_path or (fallback_dir / "channels.yaml"),
        "candidates_path": explicit_cand or default_candidates_path or (fallback_dir / "candidates.yaml"),
    }
