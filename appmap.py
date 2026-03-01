# ── Global app map (works on all Android phones) ──────────────────────────
_APP_MAP_GLOBAL = {
    'youtube':      'com.google.android.youtube',
    'maps':         'com.google.android.apps.maps',
    'gmail':        'com.google.android.gm',
    'chrome':       'com.android.chrome',
    'meet':         'com.google.android.apps.meet',
    'drive':        'com.google.android.apps.docs',
    'docs':         'com.google.android.apps.docs',
    'photos':       'com.google.android.apps.photos',
    'play store':   'com.android.vending',
    'whatsapp':     'com.whatsapp',
    'instagram':    'com.instagram.android',
    'telegram':     'org.telegram.messenger',
    'twitter':      'com.twitter.android',
    'x':            'com.twitter.android',
    'facebook':     'com.facebook.katana',
    'snapchat':     'com.snapchat.android',
    'discord':      'com.discord',
    'signal':       'org.thoughtcrime.securesms',
    'threads':      'com.instagram.barcelona',
    'spotify':      'com.spotify.music',
    'netflix':      'com.netflix.mediaclient',
    'settings':     'com.android.settings',
    'calculator':   'com.android.calculator2',
    'clock':        'com.android.deskclock',
    'contacts':     'com.android.contacts',
    'files':        'com.android.documentsui',
}

# ── Per-brand overrides ────────────────────────────────────────────────────
_APP_MAP_SAMSUNG = {
    'camera':           'com.sec.android.app.camera',
    'gallery':          'com.sec.android.gallery3d',
    'contacts':         'com.samsung.android.contacts',
    'messages':         'com.samsung.android.messaging',
    'phone':            'com.samsung.android.dialer',
    'clock':            'com.sec.android.app.clockpackage',
    'calculator':       'com.sec.android.app.popupcalculator',
    'files':            'com.sec.android.app.myfiles',
    'my files':         'com.sec.android.app.myfiles',
    'bixby':            'com.samsung.android.bixby.agent',
    'samsung pay':      'com.samsung.android.spay',
    'samsung wallet':   'com.samsung.android.spay',
    'galaxy store':     'com.sec.android.app.samsungapps',
    'samsung health':   'com.sec.android.app.shealth',
    'samsung notes':    'com.samsung.android.app.notes',
    'samsung internet': 'com.sec.android.app.sbrowser',
    'themes':           'com.samsung.android.themestore',
}

_APP_MAP_XIAOMI = {
    'camera':           'com.android.camera',
    'gallery':          'com.miui.gallery',
    'contacts':         'com.miui.contacts',
    'messages':         'com.xiaomi.smshub',
    'phone':            'com.android.contacts',
    'clock':            'com.android.deskclock',
    'calculator':       'com.miui.calculator',
    'files':            'com.mi.android.globalFileexplorer',
    'file manager':     'com.mi.android.globalFileexplorer',
    'themes':           'com.android.thememanager',
    'mi store':         'com.xiaomi.mishop',
    'mi music':         'com.miui.player',
    'mi video':         'com.miui.video',
    'mi browser':       'com.mi.globalbrowser',
    'security':         'com.miui.securitycenter',
    'mi home':          'com.xiaomi.smarthome',
}

_APP_MAP_REALME = {
    'camera':           'com.android.camera',
    'gallery':          'com.coloros.gallery3d',
    'contacts':         'com.android.contacts',
    'messages':         'com.android.mms',
    'phone':            'com.android.dialer',
    'files':            'com.coloros.filemanager',
    'file manager':     'com.coloros.filemanager',
    'clock':            'com.android.deskclock',
    'calculator':       'com.android.calculator2',
    'themes':           'com.oplus.theme',
    'realme store':     'com.realmeapp.store',
    'security':         'com.coloros.phonemanager',
}

_APP_MAP_VIVO = {
    'camera':           'com.vivo.camera',
    'gallery':          'com.vivo.gallery',
    'contacts':         'com.vivo.contacts',
    'messages':         'com.vivo.mms',
    'phone':            'com.android.dialer',
    'files':            'com.vivo.filemanager',
    'file manager':     'com.vivo.filemanager',
    'clock':            'com.android.deskclock',
    'calculator':       'com.android.calculator2',
    'vivo store':       'com.bbk.appstore',
    'themes':           'com.vivo.themestore',
    'security':         'com.iqoo.secure',
    'jovi':             'com.vivo.assistant',
}

_APP_MAP_OPPO = {
    'camera':           'com.oppo.camera',
    'gallery':          'com.coloros.gallery3d',
    'contacts':         'com.coloros.contacts',
    'messages':         'com.coloros.mms',
    'phone':            'com.android.dialer',
    'files':            'com.coloros.filemanager',
    'file manager':     'com.coloros.filemanager',
    'clock':            'com.android.deskclock',
    'calculator':       'com.coloros.calculator',
    'oppo store':       'com.oppo.market',
    'themes':           'com.oplus.theme',
    'security':         'com.coloros.phonemanager',
    'breeno':           'com.nearme.voice.assistant',
}

_APP_MAP_ONEPLUS = {
    'camera':           'com.oneplus.camera',
    'gallery':          'com.oneplus.gallery',
    'contacts':         'com.android.contacts',
    'messages':         'com.android.mms',
    'phone':            'com.google.android.dialer',
    'files':            'com.oneplus.filemanager',
    'file manager':     'com.oneplus.filemanager',
    'clock':            'com.oneplus.deskclock',
    'calculator':       'com.android.calculator2',
    'oneplus store':    'com.oneplus.store',
    'shelf':            'net.oneplus.launcher',
    'weather':          'net.oneplus.weather',
}

_APP_MAP_MOTOROLA = {
    'camera':           'com.motorola.camera3',
    'gallery':          'com.motorola.gallery3d',
    'contacts':         'com.android.contacts',
    'messages':         'com.google.android.apps.messaging',
    'phone':            'com.android.dialer',
    'files':            'com.android.documentsui',
    'clock':            'com.android.deskclock',
    'calculator':       'com.android.calculator2',
    'moto':             'com.motorola.targetnotif',
    'moto actions':     'com.motorola.motodisplay',
}

# Brand keyword → map
_BRAND_MAPS = {
    'samsung':  _APP_MAP_SAMSUNG,
    'xiaomi':   _APP_MAP_XIAOMI,
    'redmi':    _APP_MAP_XIAOMI,
    'poco':     _APP_MAP_XIAOMI,
    'realme':   _APP_MAP_REALME,
    'vivo':     _APP_MAP_VIVO,
    'oppo':     _APP_MAP_OPPO,
    'oneplus':  _APP_MAP_ONEPLUS,
    'motorola': _APP_MAP_MOTOROLA,
    'moto':     _APP_MAP_MOTOROLA,
}

# Candidate fallback lists for unknown brands
_PKG_CANDIDATES = {
    'camera':   ['com.sec.android.app.camera','com.vivo.camera','com.oppo.camera',
                 'com.oneplus.camera','com.motorola.camera3','com.android.camera'],
    'phone':    ['com.samsung.android.dialer','com.google.android.dialer',
                 'com.android.contacts','com.android.dialer'],
    'messages': ['com.samsung.android.messaging','com.xiaomi.smshub','com.vivo.mms',
                 'com.coloros.mms','com.google.android.apps.messaging','com.android.mms'],
    'gallery':  ['com.sec.android.gallery3d','com.miui.gallery','com.coloros.gallery3d',
                 'com.vivo.gallery','com.oneplus.gallery','com.motorola.gallery3d',
                 'com.google.android.apps.photos'],
}

# ── Per-session device info store ──────────────────────────────────────────
_device_info: dict[str, dict] = {}   # session_id → {brand, model, name}

def _get_app_map_for_session(session_id: str) -> dict:
    """Return merged app map: global + brand overrides for this session's device."""
    info  = _device_info.get(session_id, {})
    brand = info.get("brand", "").lower()
    merged = dict(_APP_MAP_GLOBAL)
    for key, brand_map in _BRAND_MAPS.items():
        if key in brand:
            merged.update(brand_map)
            break
    return merged

def _resolve_package(app_name: str, session_id: str) -> tuple[str, str]:
    """
    Returns (package_id, resolved_app_name).
    Tries brand map first, then global, then candidates.
    """
    app_map = _get_app_map_for_session(session_id)
    lower   = app_name.lower().strip()

    # Exact match
    if lower in app_map:
        return app_map[lower], lower

    # Partial match
    for k, v in app_map.items():
        if k in lower or lower in k:
            return v, k

    # Candidate fallback (returns first candidate, Android app verifies)
    candidates = _PKG_CANDIDATES.get(lower, [])
    if candidates:
        return candidates[0], lower

    return "", app_name