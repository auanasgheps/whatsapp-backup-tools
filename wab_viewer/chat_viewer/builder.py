"""Bundle assembler for wab_viewer modular JavaScript and CSS sources."""

from pathlib import Path

_CHAT_VIEWER_DIR = Path(__file__).resolve().parent
_JS_DIR = _CHAT_VIEWER_DIR / "js"
_CSS_DIR = _CHAT_VIEWER_DIR / "css"

MODULE_ORDER = [
    "00_state.js",
    "00b_i18n.js",
    "01_utils_text.js",
    "02_utils_ui.js",
    "03_navigation.js",
    "04_message_window.js",
    "05_grouping.js",
    "06_scroll_engine.js",
    "07_bubble_render.js",
    "08_bubble_media.js",
    "09_player_video_notes.js",
    "10_player_voice_notes.js",
    "11_bubble_media_archived.js",
    "12_lightbox.js",
    "13_gallery_virtualization.js",
    "14_gallery_video_probe.js",
    "15_gallery_audio_and_cards.js",
    "16_gallery_render.js",
    "17_gallery_filters_and_stream.js",
    "18_gallery_archive.js",
    "19_search.js",
    "20_date_picker.js",
    "21_panel_chat_info.js",
    "22_panel_starred_chat.js",
    "23_panel_pinned.js",
    "24_panel_starred_sidebar.js",
    "25_calls.js",
    "26_jump_engine.js",
    "27_modal_message_details.js",
    "28_settings_and_indexing.js",
    "29_modal_map.js",
    "30_bootstrap.js",
    "31_communities.js",
    "32a_stats_shared.js",
    "32b_stats_global.js",
    "32c_stats_chat.js",
    "33_contacts.js",
    "34_stats_media_pie.js",
    "35a_vt_controls_and_stream.js",
    "35b_vt_captions.js",
    "35c_vt_drawer_and_batch.js",
    "35d_vt_drawer_actions.js",
    "35e_vt_settings_and_tasks.js",
    "36_export.js",
    "37_export_zip_import.js",
]

CSS_MODULE_ORDER = [
    "00_tokens_and_resets.css",
    "01_layout_shell.css",
    "02_settings_modal.css",
    "03_chat_list.css",
    "04_chat_pane.css",
    "05_messages.css",
    "06_player_voice.css",
    "07_media_bubbles.css",
    "08_cards_vcard_polls.css",
    "09_lightbox_and_empty.css",
    "10_chat_toolbar_menu.css",
    "11_gallery.css",
    "12_gallery_links.css",
    "13_search_and_msg_details.css",
    "14_location_and_previews.css",
    "15_drawers_chat_info_starred.css",
    "16_alerts_and_highlights.css",
    "17_calls.css",
    "18_phone_layout.css",
    "19_communities.css",
    "20_stats.css",
    "21_stats_voice.css",
    "22_stats_timeline.css",
    "23_contacts.css",
    "24_stats_pie.css",
    "25_voice_transcription.css",
    "26_voice_transcription_schedule.css",
    "27_export_modal.css",
    "28_stats_sections.css",
    "29_export_zip_import.css",
]

_CACHED_BUNDLE: str | None = None
_CACHED_CSS_BUNDLE: str | None = None


def assemble_app_js() -> str:
    """Concatenate modular JS files in exact order within the top-level IIFE."""
    parts = [
        "// WhatsApp Backup Tools - Web Viewer Application Bundle\n",
        "// Assembled in-memory from wab_viewer/chat_viewer/js/*.js.\n\n",
        "(function () {\n  'use strict';\n\n",
    ]
    for mod_name in MODULE_ORDER:
        file_path = _JS_DIR / mod_name
        if not file_path.is_file():
            raise FileNotFoundError(f"Missing required JS module: {mod_name}")
        content = file_path.read_text(encoding="utf-8").strip()
        parts.append(
            "  // ============================================================================\n"
        )
        parts.append(f"  // MODULE: {mod_name}\n")
        parts.append(
            "  // ============================================================================\n\n"
        )
        parts.append(content)
        parts.append("\n\n")
    parts.append("})();\n")
    return "".join(parts)


def get_bundle_content(debug: bool) -> str:
    """Return the assembled JavaScript bundle, caching in memory when not in debug mode."""
    global _CACHED_BUNDLE
    if debug or _CACHED_BUNDLE is None:
        _CACHED_BUNDLE = assemble_app_js()
    return _CACHED_BUNDLE


def assemble_app_css() -> str:
    """Concatenate modular CSS files in exact order."""
    parts = [
        "/* WhatsApp Backup Tools - Web Viewer Stylesheet Bundle */\n",
        "/* Assembled in-memory from wab_viewer/chat_viewer/css/*.css */\n\n",
    ]
    for mod_name in CSS_MODULE_ORDER:
        file_path = _CSS_DIR / mod_name
        if not file_path.is_file():
            raise FileNotFoundError(f"Missing required CSS module: {mod_name}")
        content = file_path.read_text(encoding="utf-8").strip()
        parts.append(
            "/* ============================================================================ */\n"
        )
        parts.append(f"/* MODULE: {mod_name} */\n")
        parts.append(
            "/* ============================================================================ */\n\n"
        )
        parts.append(content)
        parts.append("\n\n")
    return "".join(parts)


def get_css_bundle_content(debug: bool) -> str:
    """Return the assembled CSS bundle, caching in memory when not in debug mode."""
    global _CACHED_CSS_BUNDLE
    if debug or _CACHED_CSS_BUNDLE is None:
        _CACHED_CSS_BUNDLE = assemble_app_css()
    return _CACHED_CSS_BUNDLE


_STATIC_EXPORT_DIR = _CHAT_VIEWER_DIR / "static_export"

STATIC_EXPORT_CSS_MODULES = [
    "00_tokens_and_resets.css",
    "05_messages.css",
    "06_player_voice.css",
    "07_media_bubbles.css",
    "08_cards_vcard_polls.css",
    "09_lightbox_and_empty.css",
    "13_search_and_msg_details.css",
    "14_location_and_previews.css",
    "16_alerts_and_highlights.css",
    "17_calls.css",
]

STATIC_EXPORT_JS_MODULES = [
    "01_utils_text.js",
    "02_utils_ui.js",
    "05_grouping.js",
    "07_bubble_render.js",
    "08_bubble_media.js",
    "09_player_video_notes.js",
    "10_player_voice_notes.js",
    "11_bubble_media_archived.js",
    "12_lightbox.js",
    "29_modal_map.js",
]


def assemble_static_export_css() -> str:
    """Assemble the CSS subset and shell stylesheet for offline static HTML exports."""
    parts = ["/* Static Chat Export Stylesheet */\n\n"]
    for mod_name in STATIC_EXPORT_CSS_MODULES:
        file_path = _CSS_DIR / mod_name
        if not file_path.is_file():
            raise FileNotFoundError(f"Missing required CSS module: {mod_name}")
        parts.append(file_path.read_text(encoding="utf-8").strip())
        parts.append("\n\n")
    shell_css = _STATIC_EXPORT_DIR / "static_export_shell.css"
    parts.append(shell_css.read_text(encoding="utf-8").strip())
    parts.append("\n")
    return "".join(parts)


def assemble_static_export_js() -> str:
    """Assemble the offline runtime shim and reused bubble/media/lightbox JS modules."""
    parts = [
        "// Static Chat Export Bundle\n",
        "(function () {\n  'use strict';\n\n",
        (_STATIC_EXPORT_DIR / "static_export_i18n.js").read_text(encoding="utf-8").strip(),
        "\n\n",
        (_STATIC_EXPORT_DIR / "static_export_runtime.js").read_text(encoding="utf-8").strip(),
        "\n\n",
    ]
    for mod_name in STATIC_EXPORT_JS_MODULES:
        file_path = _JS_DIR / mod_name
        if not file_path.is_file():
            raise FileNotFoundError(f"Missing required JS module: {mod_name}")
        parts.append(f"  // MODULE: {mod_name}\n")
        parts.append(file_path.read_text(encoding="utf-8").strip())
        parts.append("\n\n")
    parts.append("  initStaticExport();\n})();\n")
    return "".join(parts)
