# -*- mode: python ; coding: utf-8 -*-
import os
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata

block_cipher = None

backend_dir = os.path.abspath(os.path.join(SPECPATH, "..", "..", "backend"))

hiddenimports = [
    "uvicorn",
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespans",
    "uvicorn.lifespans.on",
    "fastapi",
    "fastapi.responses",
    "fastapi.middleware.cors",
    "fastapi.middleware.gzip",
    "starlette",
    "starlette.middleware",
    "pydantic",
    "pydantic_settings",
    "sqlalchemy",
    "sqlalchemy.dialects.sqlite",
    "structlog",
    "prometheus_client",
    "sqlite3",
    "cryptography",
    "cryptography.hazmat.primitives.ciphers.aead",
    "keyring",
    "keyring.backends",
    "keyring.backends.macOS",
    "keyring.backends.Windows",
    "qrcode",
    "qrcode.image.svg",
    "pymupdf",
    "docx",
    "pptx",
    "reportlab",
    "core",
    "core.paths",
    "core.api",
    "core.api.v1",
    "core.api.v1.api",
    "core.api.v1.routes_auth",
    "core.api.v1.routes_data",
    "core.api.v1.routes_desktop",
    "core.api.v1.routes_documents",
    "core.api.v1.routes_jobs",
    "core.api.v1.routes_platform",
    "core.api.v1.routes_system",
    "core.auth",
    "core.auth.crypto",
    "core.auth.totp",
    "core.auth.google_oauth",
    "core.auth.rbac",
    "core.security",
    "core.security.credentials",
    "core.system",
    "core.system.backup",
    "core.documents",
    "core.documents.ocr_engine",
    "core.documents.parsers",
    "core.documents.pipeline",
    "core.reports",
    "core.reports.exporter",
    "core.hardware",
    "core.hardware.detector",
    "core.hardware.models",
    "core.engines",
    "core.engines.execution",
    "core.services.attachments",
    "PIL",
    "PIL.Image",
    "openpyxl",
    "joblib",
    "passlib",
    "passlib.handlers.bcrypt",
    "jose",
    "pyotp",
    "cryptography.hazmat.primitives.kdf.hkdf",
    "core.config",
    "core.context",
    "core.guardrails",
    "core.guardrails.engine",
    "core.prompts",
    "core.prompts.registry",
    "core.rag",
    "core.rag.store",
    "core.rag.retriever",
    "core.cache",
    "core.cache.llm_cache",
    "core.mcp",
    "core.mcp.registry",
    "core.evaluations",
    "core.evaluations.evaluator",
    "core.middleware",
    "core.middleware.security",
    "core.middleware.profiling",
    "core.models",
    "core.models.models",
    "core.repositories",
    "core.repositories.database",
    "core.schemas",
    "core.schemas.api_schemas",
    "core.telemetry",
    "core.services",
    "core.services.connector_service",
    "core.services.data_service",
    "core.services.llm_service",
    "core.services.model_router",
    "core.services.ml_service",
    "core.services.orchestration_service",
]

def _non_test_submodule(name: str) -> bool:
    parts = name.split(".")
    return not any(p in ("tests", "test", "testing", "_pytest") for p in parts)


for pkg in [
    "core",
    "sklearn",
    "scipy",
    "pandas",
    # "polars" removed: never imported by the backend (audit), only added bundle size
    "pyarrow",
    "shap",
    "xgboost",
    "lightgbm",
    "docx",
    "pptx",
    "reportlab",
    "keyring",
    "PIL",
]:
    try:
        hiddenimports += collect_submodules(pkg, filter=_non_test_submodule)
    except Exception:
        pass

datas = []
binaries = []
for pkg in ["xgboost", "lightgbm", "catboost", "shap", "pymupdf"]:
    try:
        binaries += collect_dynamic_libs(pkg)
    except Exception:
        pass

_homebrew_omp_path = None
if sys.platform == "darwin":
    omp_candidates = [
        "/opt/homebrew/opt/libomp/lib/libomp.dylib",
        "/usr/local/opt/libomp/lib/libomp.dylib",
        "/opt/homebrew/lib/libomp.dylib",
        "/usr/local/lib/libomp.dylib",
    ]
    try:
        import subprocess
        brew_prefix = subprocess.check_output(["brew", "--prefix", "libomp"], text=True, stderr=subprocess.DEVNULL).strip()
        if brew_prefix:
            omp_candidates.insert(0, os.path.join(brew_prefix, "lib", "libomp.dylib"))
    except Exception:
        pass
    for omp_candidate in omp_candidates:
        if os.path.exists(omp_candidate):
            _homebrew_omp_path = os.path.realpath(omp_candidate)
            binaries.append((_homebrew_omp_path, "."))
            binaries.append((_homebrew_omp_path, "xgboost/lib"))
            binaries.append((_homebrew_omp_path, "xgboost/.dylibs"))
            break

for pkg in ["certifi", "xgboost", "lightgbm", "catboost", "shap"]:
    try:
        datas += collect_data_files(pkg)
    except Exception:
        pass

# Bundle PaddleOCR / PaddlePaddle safely on supported architectures (macOS ARM64 / Windows x64 / Linux)
try:
    import paddleocr  # noqa: F401
    for pkg in ["paddle", "paddleocr", "paddlex", "onnxruntime", "pyclipper", "shapely", "cv2", "pypdfium2", "yaml", "imagesize", "colorlog", "prettytable", "chardet", "ruamel", "ujson", "bidi"]:
        try:
            hiddenimports += collect_submodules(pkg, filter=_non_test_submodule)
        except Exception:
            pass
    for pkg in ["paddle", "onnxruntime", "cv2", "pypdfium2"]:
        try:
            binaries += collect_dynamic_libs(pkg)
        except Exception:
            pass
    for pkg in ["paddle", "paddleocr", "paddlex"]:
        try:
            datas += collect_data_files(pkg)
        except Exception:
            pass
    for meta_pkg in [
        "PyYAML", "aiohttp", "aistudio-sdk", "bce-python-sdk", "chardet", "colorlog",
        "fastapi", "filelock", "huggingface-hub", "imagesize", "joblib", "langchain-core",
        "lxml", "modelscope", "numpy", "onnxruntime", "opencv-contrib-python", "openpyxl",
        "packaging", "paddleocr", "paddlepaddle", "paddlex", "pandas", "pillow",
        "prettytable", "py-cpuinfo", "pyclipper", "pydantic", "pypdfium2", "python-bidi",
        "python-docx", "python-pptx", "requests", "ruamel.yaml", "safetensors",
        "scikit-learn", "scipy", "shapely", "starlette", "tqdm", "typing-extensions",
        "ujson", "uvicorn", "yarl",
    ]:
        try:
            datas += copy_metadata(meta_pkg)
        except Exception:
            pass
except Exception:
    pass

a = Analysis(
    [os.path.join(backend_dir, "desktop_entry.py")],
    pathex=[backend_dir],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "torch", "tensorflow", "test"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

if sys.platform == "darwin" and _homebrew_omp_path:
    a.binaries = [
        (item[0], _homebrew_omp_path, "BINARY")
        if item[0] in ("libomp.dylib", "sklearn/.dylibs/libomp.dylib")
        else item
        for item in a.binaries
    ]
    if not any(item[0] == "libomp.dylib" for item in a.binaries):
        a.binaries.append(("libomp.dylib", _homebrew_omp_path, "BINARY"))

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

# Build layout. Default stays "onefile" (single externalBin, unchanged for the
# Windows .bat and current Tauri config). AGENTIX_PYI_MODE=onedir produces a
# folder build that starts without decompressing the whole archive on every
# launch (see docs/engineering/PERFORMANCE_OPTIMIZATION_REPORT.md).
_PYI_MODE = os.environ.get("AGENTIX_PYI_MODE", "onefile").lower()

if _PYI_MODE == "onedir":
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="agentix-backend",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=True,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.zipfiles,
        a.datas,
        strip=False,
        upx=False,
        upx_exclude=[],
        name="agentix-backend",
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.zipfiles,
        a.datas,
        [],
        name="agentix-backend",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        upx_exclude=[],
        runtime_tmpdir=None,
        console=True,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
    )
