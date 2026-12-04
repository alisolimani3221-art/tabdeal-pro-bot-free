""""Inject MarketKeepService into p4a's manifest-generation step.

python-for-android v2024.01.21 calls before_apk_build before build.py renders
src/main/AndroidManifest.xml. Patch the generated distribution's build.py so
the service is inserted immediately after rendering and before Gradle runs.
"""
from pathlib import Path
import xml.etree.ElementTree as ET


ANDROID_NS = "http://schemas.android.com/apk/res/android"
SERVICE_NAME = "org.tabdeal.futuresanalyzer.MarketKeepService"

# Exact render call in python-for-android v2024.01.21's common build.py.
RENDER_MARKER = """    render(
        'AndroidManifest.tmpl.xml',
        manifest_path,
        **render_args)
"""

INJECT_AFTER_RENDER = r'''
    # Futures Analyzer: add its same-process foreground keepalive service.
    import xml.etree.ElementTree as _ET
    _manifest_text = open(manifest_path, encoding="utf-8").read()
    _manifest_root = _ET.fromstring(_manifest_text)
    _manifest_app = _manifest_root.find("application")
    if _manifest_app is None:
        raise RuntimeError("Generated Android manifest has no application element")
    _service_name = "org.tabdeal.futuresanalyzer.MarketKeepService"
    _android_ns = "http://schemas.android.com/apk/res/android"
    _existing_services = [
        item for item in _manifest_app.findall("service")
        if item.get("{{{}}}name".format(_android_ns)) == _service_name
    ]
    if len(_existing_services) > 1:
        raise RuntimeError("Duplicate MarketKeepService declarations")
    if not _existing_services:
        _service_xml = """
            <service
                android:name="org.tabdeal.futuresanalyzer.MarketKeepService"
                android:exported="false"
                android:foregroundServiceType="specialUse">
                <property
                    android:name="android.app.PROPERTY_SPECIAL_USE_FGS_SUBTYPE"
                    android:value="Continuous user-requested read-only futures market monitoring while the app is backgrounded" />
            </service>
        """
        if "</application>" not in _manifest_text:
            raise RuntimeError("Could not locate application closing tag")
        _manifest_text = _manifest_text.replace(
            "</application>", _service_xml + "\n</application>", 1
        )
        _validated_manifest = _ET.fromstring(_manifest_text)
        _validated_app = _validated_manifest.find("application")
        _validated_service = next(
            (
                item for item in _validated_app.findall("service")
                if item.get("{{{}}}name".format(_android_ns)) == _service_name
            ),
            None,
        )
        if _validated_service is None:
            raise RuntimeError("MarketKeepService missing after manifest injection")
        if _validated_service.get("{{{}}}exported".format(_android_ns)) != "false":
            raise RuntimeError("MarketKeepService exported flag is unsafe")
        if _validated_service.get("{{{}}}foregroundServiceType".format(_android_ns)) != "specialUse":
            raise RuntimeError("MarketKeepService foreground type is missing")
        open(manifest_path, "w", encoding="utf-8").write(_manifest_text)
        print("Validated same-process MarketKeepService in AndroidManifest.xml")
'''


def before_apk_build(toolchain):
    """Patch p4a build.py to inject the service after manifest rendering."""
    build_script = Path(toolchain._dist.dist_dir) / "build.py"
    if not build_script.is_file():
        raise RuntimeError("python-for-android build.py was not found: {}".format(build_script))

    source = build_script.read_text(encoding="utf-8")
    if "Futures Analyzer: add its same-process foreground keepalive service." in source:
        print("MarketKeepService manifest injection already installed")
        return
    if RENDER_MARKER not in source:
        raise RuntimeError(
            "Could not locate the expected python-for-android manifest render call in {}".format(
                build_script
            )
        )

    patched = source.replace(
        RENDER_MARKER, RENDER_MARKER + INJECT_AFTER_RENDER, 1
    )
    if patched == source:
        raise RuntimeError("Failed to patch python-for-android manifest generation")
    compile(patched, str(build_script), "exec")
    build_script.write_text(patched, encoding="utf-8")
    print("Installed MarketKeepService injection after manifest rendering")
