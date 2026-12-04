"""Inject the same-process market keepalive service into the generated manifest.

Buildozer 1.5 / python-for-android v2024.01.21 incorrectly quotes the
application-arguments XML fragment as an attribute string. This hook runs
after manifest rendering but before Gradle parses it.
"""
from pathlib import Path
import re
import xml.etree.ElementTree as ET


ANDROID_NS = "http://schemas.android.com/apk/res/android"
SERVICE_NAME = "org.tabdeal.futuresanalyzer.MarketKeepService"

SERVICE_XML = """
    <service
        android:name="org.tabdeal.futuresanalyzer.MarketKeepService"
        android:exported="false"
        android:foregroundServiceType="specialUse">
        <property
            android:name="android.app.PROPERTY_SPECIAL_USE_FGS_SUBTYPE"
            android:value="Continuous user-requested read-only futures market monitoring while the app is backgrounded" />
    </service>
"""


def before_apk_build(toolchain):
    """Add and validate MarketKeepService before Gradle manifest processing."""
    manifest_path = (
        Path(toolchain._dist.dist_dir)
        / "src"
        / "main"
        / "AndroidManifest.xml"
    )
    if not manifest_path.is_file():
        raise RuntimeError(
            "Generated AndroidManifest.xml was not found: {}".format(manifest_path)
        )

    original = manifest_path.read_text(encoding="utf-8")
    root = ET.fromstring(original)
    if root.tag != "manifest":
        raise RuntimeError("Unexpected Android manifest root element")

    application = root.find("application")
    if application is None:
        raise RuntimeError("Generated Android manifest has no application element")

    existing = [
        item for item in application.findall("service")
        if item.get("{{{}}}name".format(ANDROID_NS)) == SERVICE_NAME
    ]
    if existing:
        if len(existing) != 1:
            raise RuntimeError("Duplicate MarketKeepService declarations")
        return

    if not re.search(r"</application\\s*>", original):
        raise RuntimeError("Could not locate application closing tag")

    updated, count = re.subn(
        r"</application\\s*>",
        SERVICE_XML + "\\n</application>",
        original,
        count=1,
    )
    if count != 1:
        raise RuntimeError("Failed to inject MarketKeepService")

    # Validate the exact output Gradle will consume, not merely the fragment.
    validated = ET.fromstring(updated)
    app = validated.find("application")
    service = next(
        (
            item for item in app.findall("service")
            if item.get("{{{}}}name".format(ANDROID_NS)) == SERVICE_NAME
        ),
        None,
    )
    if service is None:
        raise RuntimeError("MarketKeepService missing after manifest injection")
    if service.get("{{{}}}exported".format(ANDROID_NS)) != "false":
        raise RuntimeError("MarketKeepService exported flag is unsafe")
    if service.get("{{{}}}foregroundServiceType".format(ANDROID_NS)) != "specialUse":
        raise RuntimeError("MarketKeepService foreground type is missing")

    manifest_path.write_text(updated, encoding="utf-8")
    print("Validated same-process MarketKeepService in AndroidManifest.xml")
