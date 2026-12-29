"""등록 프로젝트 레지스트리. 팀 탐색(agent_team)과 별개로, 사람이 명시한 등록과 표시 설정만 저장한다."""

import fcntl
import json
import os
import re
import secrets
import stat
import tempfile
import threading
import time
import unicodedata
import uuid
from contextlib import contextmanager
from pathlib import Path

if __package__ and "." in __package__:
    from .agent_team import scan_teams
else:
    from modules.agent_team import scan_teams

ICONS = ("folder", "terminal", "globe", "flask", "blocks", "bot")
PROVIDERS = ("claude", "codex", "antigravity")
MODULES = ("agent_team", "repo")
CONFIRM_SEC = 5 * 60    # 새 폴더 확인 화면이 유효한 시간
MAX_SEEN = 500          # 읽음 표시를 남길 요청 수. 넘으면 오래된 것부터 지운다
MAX_FOLDERS = 500       # 폴더 목록 한 번에 보낼 개수
NAME_RE = re.compile(r"\w(?:[\w .-]*[\w-])?")   # 구분자, 숨김 이름, 끝의 점·공백을 막는다
DRIVE_RE = re.compile(r"/|/mnt(?:/[A-Za-z])?")   # 디스크 전체와 WSL의 Windows 드라이브 전체
OUTSIDE = "허용된 탐색 경로 밖입니다. 탐색 경로 설정에서 상위 폴더를 먼저 추가하세요."


class RegistryError(Exception):
    def __init__(self, status, message, **extra):
        super().__init__(message)
        self.status, self.extra = status, extra


def default_path():
    return Path.home() / ".config" / "control-center" / "projects.json"


def same_folder(a, b):
    """대소문자만 다른 Windows 경로처럼 글자는 달라도 같은 폴더인 경우까지 본다."""
    if str(a) == str(b):
        return True
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def text_field(value, label, limit):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit or not value.strip().isprintable():
        raise RegistryError(400, f"{label}은(는) 1~{limit}자의 글자여야 합니다.")
    return value.strip()


def absolute(value):
    """입력 경로 -> 링크를 푼 절대 경로. 있는지는 여기서 알려 주지 않는다."""
    path = text_field(value, "경로", 4096)
    try:
        path = Path(path).expanduser()
        if path.is_absolute():
            return path.resolve()
    except (OSError, RuntimeError, ValueError):
        pass
    raise RegistryError(400, "절대 경로를 입력하세요.")


def unreadable(folders):
    """읽을 수 없는 탐색 폴더. glob은 없거나 막힌 폴더를 빈 폴더처럼 넘겨서 따로 확인해야 한다."""
    bad = []
    for folder in folders:
        try:
            with os.scandir(folder):
                pass
        except OSError:
            bad.append(str(folder))
    return bad


class Registry:
    def __init__(self, path=None, scan_folders=(), create_root=None, clock=time.time):
        self.path = Path(path or default_path())
        self.scan_folders = [str(Path(f).resolve()) for f in scan_folders]   # --scan 인자. 추천의 출처일 뿐 등록이 아니다
        self.create_root = Path(create_root or Path.home() / "projects")
        self.clock = clock
        self.token = secrets.token_urlsafe(32)
        self.confirms = {}
        self.create_lock = threading.Lock()

    # ── 저장 ────────────────────────────────────────────────────────────────

    def load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"schema_version": 1, "scan_roots": [], "projects": []}
        except (OSError, ValueError) as e:
            raise RegistryError(500, f"등록 정보를 읽지 못했습니다. 파일은 그대로 두었습니다: {self.path} ({type(e).__name__})")
        ok = (isinstance(data, dict) and data.get("schema_version") in (1, 2)
              and isinstance(data.get("scan_roots"), list) and all(isinstance(r, str) for r in data["scan_roots"])
              and isinstance(data.get("projects"), list)
              and all(isinstance(p, dict) and all(isinstance(p.get(k), str) for k in ("id", "display_name", "canonical_path"))
                      for p in data["projects"])
              and all(isinstance(data.get(k, {}), dict) for k in ("seen_requests", "checked_requests")))
        if not ok:
            raise RegistryError(500, f"등록 정보의 형식이 맞지 않습니다. 파일은 그대로 두었습니다: {self.path}")
        return data

    def save(self, data):
        target = Path(os.path.realpath(self.path))   # 설정 파일이 링크여도 링크를 지우지 않는다
        fd, temp = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)   # mkstemp는 0600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, target)
        except BaseException:
            os.unlink(temp)
            raise

    @contextmanager
    def edit(self):
        """잠금 안에서 최신 파일을 읽고, 블록이 오류 없이 끝났을 때만 저장한다. 다른 탭·다른 서버와도 겹치지 않는다."""
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            lock = open(self.path.with_name(self.path.name + ".lock"), "a")
        except OSError as e:
            raise RegistryError(500, f"등록 정보를 저장할 수 없습니다: {self.path} ({type(e).__name__})")
        with lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = self.load()
            before = json.dumps(data)
            yield data
            if json.dumps(data) == before:
                return
            try:
                self.save(data)
            except OSError as e:
                raise RegistryError(500, f"등록 정보를 저장하지 못했습니다: {self.path} ({type(e).__name__})")

    # ── 읽기 ────────────────────────────────────────────────────────────────

    @staticmethod
    def modules(p):
        """모듈 켜짐. 목록이 없거나 읽을 수 없으면 지금처럼 모두 켠다. 빈 목록은 모두 끔."""
        chosen = p.get("enabled_modules")
        return {m: not isinstance(chosen, list) or m in chosen for m in MODULES}

    def disabled(self, module):
        """이 모듈을 끈 프로젝트의 경로. 등록 정보를 못 읽으면 아무것도 끄지 않는다."""
        try:
            return {p["canonical_path"] for p in self.load()["projects"] if not self.modules(p)[module]}
        except RegistryError:
            return set()

    def view(self, teams=()):
        data = self.load()
        linked = {}
        for repo, team, *_ in teams:
            linked.setdefault(str(Path(repo).resolve()), []).append(team)
        return {"projects": [self.public(p, linked) for p in data["projects"]],
                "scan_roots": [{"path": r, "confirmed": r in data["scan_roots"], "exists": os.path.isdir(r)}
                               for r in dict.fromkeys([*data["scan_roots"], *self.scan_folders])],
                "seen_requests": data.get("seen_requests", {}),
                "create_root": str(self.create_root), "token": self.token}

    @staticmethod
    def public(p, linked=None):
        return {"id": p["id"], "display_name": p["display_name"], "canonical_path": p["canonical_path"],
                "icon": p.get("icon") if p.get("icon") in ICONS else ICONS[0], "favorite": p.get("favorite") is True,
                "archived_at": p.get("archived_at"), "last_opened_at": p.get("last_opened_at"),
                "exists": os.path.isdir(p["canonical_path"]), "teams": (linked or {}).get(p["canonical_path"], []),
                "mailbox": os.path.isdir(os.path.join(p["canonical_path"], ".agent-mail"))
                           or any(Path(p["canonical_path"]).glob(".agent-mail-?*")),
                "default_provider": p["default_provider"] if isinstance(p.get("default_provider"), str) else None,
                "enabled_modules": [str(m) for m in p["enabled_modules"]] if isinstance(p.get("enabled_modules"), list) else None,
                "modules": Registry.modules(p)}

    def folders(self, root, relative=""):
        """확인된 탐색 경로 아래 한 단계의 폴더 목록."""
        data = self.load()
        if root not in data["scan_roots"]:
            raise RegistryError(403, OUTSIDE)
        try:
            base = Path(root)
            here = (base / relative).resolve()
            if base.resolve() != base or not here.is_relative_to(base):
                raise RegistryError(403, OUTSIDE)
            known = {p["canonical_path"]: p for p in data["projects"]}
            found = []
            for child in sorted(here.iterdir(), key=lambda c: c.name.casefold()):
                if child.name.startswith(".") or not child.is_dir():
                    continue
                real = child.resolve()
                if real != base and real.is_relative_to(base):   # 밖을 가리키는 링크는 보이지 않게 한다
                    p = known.get(str(real))
                    found.append({"name": child.name, "path": str(real), "relative": str(real.relative_to(base)),
                                  "project_id": p and p["id"], "archived": bool(p and p.get("archived_at"))})
        except (OSError, RuntimeError, ValueError):
            raise RegistryError(404, "폴더를 읽을 수 없습니다.")
        parent = None if here == base else str(here.parent.relative_to(base))
        return {"root": root, "path": str(here), "relative": str(here.relative_to(base)), "parent": parent,
                "folders": found[:MAX_FOLDERS], "truncated": len(found) > MAX_FOLDERS}

    def candidates(self, data=None):
        """--scan과 확인된 탐색 경로에서 찾은 미등록 프로젝트. 보관한 것도 다시 추천하지 않는다."""
        data = data or self.load()
        found = {}
        roots = list(dict.fromkeys([*data["scan_roots"], *self.scan_folders]))
        for root in roots:
            for repo, team, _ in scan_teams([Path(root)]):
                if repo.is_relative_to(root) and not any(same_folder(repo, p["canonical_path"]) for p in data["projects"]):
                    found.setdefault(str(repo), {"path": str(repo), "name": repo.name, "teams": []})
                    if team not in found[str(repo)]["teams"]:
                        found[str(repo)]["teams"].append(team)
        return {"candidates": list(found.values()), "unreadable": unreadable(roots)}

    # ── 등록과 수정 ─────────────────────────────────────────────────────────

    def allowed(self, path, data, candidate):
        """목록과 직접 입력은 확인된 탐색 경로 아래만. 추천에서 고른 것만 지금도 후보인지 다시 찾아본다."""
        if candidate:
            return any(c["path"] == str(path) for c in self.candidates(data)["candidates"])
        return any(path != Path(r) and path.is_relative_to(r) for r in data["scan_roots"])

    @staticmethod
    def existing(path, data):
        return next((p for p in data["projects"] if same_folder(p["canonical_path"], path)), None)

    def add(self, data, path, display_name=None, icon=None):
        project = {"id": uuid.uuid4().hex[:12], "display_name": display_name or path.name, "icon": icon or ICONS[0],
                   "canonical_path": str(path), "favorite": False, "archived_at": None, "last_opened_at": None}
        data["projects"].append(project)
        return project

    @staticmethod
    def checked(body):
        """이름과 아이콘 중 요청에 있는 것만 검사해서 돌려준다."""
        fields = {}
        if body.get("display_name") is not None:
            fields["display_name"] = text_field(body["display_name"], "이름", 80)
        if body.get("icon") is not None:
            if body["icon"] not in ICONS:
                raise RegistryError(400, f"아이콘은 {', '.join(ICONS)} 중 하나여야 합니다.")
            fields["icon"] = body["icon"]
        return fields

    def register(self, body):
        fields, path = self.checked(body), absolute(body.get("path"))
        with self.edit() as data:
            old = self.existing(path, data)
            if old:
                return {"status": "archived" if old.get("archived_at") else "existing", "project": self.public(old)}
            if not self.allowed(path, data, body.get("candidate") is True):
                raise RegistryError(403, OUTSIDE)
            if not path.is_dir() or not os.access(path, os.R_OK | os.X_OK):
                raise RegistryError(404, "읽을 수 있는 폴더가 없습니다. 경로를 확인하세요.")
            project = self.add(data, path, **fields)
        return {"status": "registered", "project": self.public(project)}

    def update(self, body):
        fields = self.checked(body)
        if "favorite" in body:
            if not isinstance(body["favorite"], bool):
                raise RegistryError(400, "favorite는 true 또는 false여야 합니다.")
            fields["favorite"] = body["favorite"]
        return self.change(body, lambda p: p.update(fields))

    def archive(self, body):
        return self.change(body, lambda p: p.update(archived_at=p.get("archived_at") or self.clock()))

    def restore(self, body):
        return self.change(body, lambda p: p.update(archived_at=None))

    def remove(self, body):
        """보관한 프로젝트를 등록 파일에서만 뺀다. 폴더, 메일함, 저장한 브리핑은 건드리지 않는다."""
        with self.edit() as data:
            project = next((p for p in data["projects"] if p["id"] == body.get("id")), None)
            if project is None:
                raise RegistryError(404, "등록된 프로젝트를 찾을 수 없습니다.")
            if not project.get("archived_at"):
                raise RegistryError(409, "보관함에 있는 프로젝트만 제거할 수 있습니다.")
            data["projects"].remove(project)
        return {"removed": project["id"]}

    def opened(self, body):
        def touch(p):
            if not p.get("archived_at") and os.path.isdir(p["canonical_path"]):
                p["last_opened_at"] = self.clock()
        return self.change(body, touch)

    def settings(self, body):
        """기본 Provider와 모듈. 처음 바꿀 때만 파일을 2로 올리고, 그 전에 원본을 남긴다. 모르는 값은 지우지 않는다."""
        wanted = body.get("modules")
        if wanted is not None and not (isinstance(wanted, dict) and all(k in MODULES and isinstance(v, bool) for k, v in wanted.items())):
            raise RegistryError(400, "모듈 설정이 올바르지 않습니다.")
        with self.edit() as data:
            project = next((p for p in data["projects"] if p["id"] == body.get("id")), None)
            if project is None:
                raise RegistryError(404, "등록된 프로젝트를 찾을 수 없습니다.")
            before = json.dumps(project)
            if "default_provider" in body:
                provider = body["default_provider"]
                if provider != project.get("default_provider"):
                    if provider is not None and provider not in PROVIDERS:
                        raise RegistryError(400, f"기본 AI 도구는 {', '.join(PROVIDERS)} 또는 지정 안 함이어야 합니다.")
                    project.pop("default_provider", None)
                    if provider:
                        project["default_provider"] = provider
            if wanted:
                now = {**self.modules(project), **wanted}
                if now != self.modules(project):
                    old = project.get("enabled_modules")
                    unknown = [m for m in old if m not in MODULES] if isinstance(old, list) else []
                    project["enabled_modules"] = [m for m in MODULES if now[m]] + unknown
            if json.dumps(project) != before and data["schema_version"] == 1:
                self.backup()
                data["schema_version"] = 2
        return {"project": self.public(project)}

    def backup(self):
        """버전 1 원본을 한 번만 남긴다. 이미 있으면 처음 것을 지킨다."""
        target = self.path.with_name(self.path.name + ".v1.bak")
        try:
            raw = self.path.read_bytes()
            with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                f.write(raw)
        except FileExistsError:
            pass
        except OSError as e:
            raise RegistryError(500, f"이전 등록 정보를 남기지 못해 저장하지 않았습니다: {target} ({type(e).__name__})")

    def change(self, body, fn):
        with self.edit() as data:
            project = next((p for p in data["projects"] if p["id"] == body.get("id")), None)
            if project is None:
                raise RegistryError(404, "등록된 프로젝트를 찾을 수 없습니다.")
            fn(project)
        return {"project": self.public(project)}

    def add_root(self, body):
        path = absolute(body.get("path"))
        if DRIVE_RE.fullmatch(str(path)):
            raise RegistryError(400, "디스크 전체는 탐색 경로로 쓸 수 없습니다. 프로젝트를 모아 둔 폴더를 고르세요.")
        if not path.is_dir() or not os.access(path, os.R_OK | os.X_OK):
            raise RegistryError(400, "읽을 수 있는 폴더가 아닙니다.")
        with self.edit() as data:
            if not any(same_folder(r, path) for r in data["scan_roots"]):
                data["scan_roots"].append(str(path))
        return {"path": str(path)}

    def remove_root(self, body):
        with self.edit() as data:
            data["scan_roots"] = [r for r in data["scan_roots"] if r != body.get("path")]
        return {"path": body.get("path")}

    def seen(self, body):
        """확인 필요 요청을 어느 버전까지 읽었는지만 남긴다. 해결됐는지는 저장하지 않고 원본에서 읽는다."""
        key, version = text_field(body.get("key"), "요청", 500), text_field(body.get("version"), "버전", 100)
        with self.edit() as data:
            marks = data.setdefault("seen_requests", {})
            marks.pop(key, None)   # 다시 넣어 가장 최근 것으로 만든다
            marks[key] = version
            for old in list(marks)[:-MAX_SEEN]:
                del marks[old]
        return {"key": key, "version": version}

    def check(self, body):
        """사용자가 "확인함"을 누른 확인 요청. 서버가 만든 key와 누른 시각만 남기고 메일함은 고치지 않는다."""
        key = body.get("key")
        if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{32}", key):
            raise RegistryError(400, "확인 요청을 찾을 수 없습니다.")
        with self.edit() as data:
            marks = data.setdefault("checked_requests", {})
            marks.setdefault(key, int(self.clock()))
            for old in list(marks)[:-MAX_SEEN]:
                del marks[old]
        return {"key": key}

    def check_marks(self):
        """등록 정보를 못 읽으면 숨기지 않고 모두 보인다."""
        try:
            return self.load().get("checked_requests", {})
        except RegistryError:
            return {}

    # ── 새 폴더 ─────────────────────────────────────────────────────────────

    def open_create_root(self):
        """링크를 따라가지 않고 연 생성 루트의 fd. mkdir를 이 fd에 묶어 확인과 생성 사이의 바꿔치기를 막는다."""
        try:
            return os.open(self.create_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            raise RegistryError(409, f"새 폴더를 만들 위치를 쓸 수 없습니다: {self.create_root}")

    def preview_create(self, body):
        """아무것도 만들지 않고, 최종 경로를 보여 줄 확인 정보를 낸다."""
        fields = self.checked(body)
        name = unicodedata.normalize("NFC", text_field(body.get("name"), "폴더 이름", 80))
        if not NAME_RE.fullmatch(name) or len(name.encode()) > 255:
            raise RegistryError(400, "폴더 이름에는 글자, 숫자, 공백, . _ - 만 쓸 수 있고 점으로 시작하거나 끝날 수 없습니다.")
        root = self.open_create_root()
        try:
            info = os.fstat(root)
            path = self.create_root.resolve() / name
            if self.existing(path, self.load()):
                raise RegistryError(409, f"이미 등록된 경로입니다: {path}")
            self.must_be_free(name, root, path)
            if not os.access(self.create_root, os.W_OK | os.X_OK):
                raise RegistryError(409, f"새 폴더를 만들 권한이 없습니다: {self.create_root}")
        finally:
            os.close(root)
        now, confirm = self.clock(), secrets.token_urlsafe(24)
        with self.create_lock:
            self.confirms = {k: c for k, c in self.confirms.items() if c["expires_at"] > now or (c["made"] and not c["project"])}
            self.confirms[confirm] = {"name": name, "path": path, "root": (info.st_dev, info.st_ino), "fields": fields,
                                      "expires_at": now + CONFIRM_SEC, "made": False, "project": None}
        return {"confirm": confirm, "path": str(path), "display_name": fields.get("display_name", name),
                "expires_at": now + CONFIRM_SEC}

    @staticmethod
    def is_folder(name, root):
        try:
            return stat.S_ISDIR(os.stat(name, dir_fd=root, follow_symlinks=False).st_mode)
        except OSError:
            return False

    @staticmethod
    def must_be_free(name, root, path):
        try:
            os.stat(name, dir_fd=root, follow_symlinks=False)
        except FileNotFoundError:
            return
        raise RegistryError(409, f"같은 이름이 이미 있습니다. 덮어쓰지 않습니다: {path}")

    def create_empty_project(self, body):
        """확인한 경로에 빈 폴더 하나를 만들고 등록한다. 같은 확인을 다시 보내면 같은 결과를 준다."""
        with self.create_lock:
            c = self.confirms.get(body.get("confirm")) if isinstance(body.get("confirm"), str) else None
            # 폴더를 이미 만들었으면 등록만 남았다. 만료시키면 같은 이름으로 다시 시작할 수도 없다
            if c is None or (c["expires_at"] <= self.clock() and not c["made"]):
                raise RegistryError(409, "확인이 없거나 만료됐습니다. 최종 경로를 다시 확인하세요.")
            if c["project"]:
                return {"status": "created", "project": self.public(c["project"])}
            root = self.open_create_root()
            try:
                info = os.fstat(root)
                if (info.st_dev, info.st_ino) != c["root"] or self.create_root.resolve() != c["path"].parent:
                    raise RegistryError(409, "확인한 뒤 생성 위치가 바뀌었습니다. 다시 확인하세요.")
                with self.edit() as data:   # 등록 정보를 읽거나 잠글 수 없으면 폴더도 만들지 않는다
                    project = self.existing(c["path"], data)
                    if project and not c["made"]:
                        raise RegistryError(409, f"이미 등록된 경로입니다: {c['path']}")
                    if not c["made"]:
                        try:
                            os.mkdir(c["name"], dir_fd=root)
                        except FileExistsError:
                            raise RegistryError(409, f"같은 이름이 이미 있습니다. 덮어쓰지 않습니다: {c['path']}")
                        except OSError as e:
                            raise RegistryError(500, f"폴더를 만들지 못했습니다: {c['path']} ({type(e).__name__})")
                        c["made"] = True
                    if not self.is_folder(c["name"], root):
                        c["made"] = False
                        del self.confirms[body["confirm"]]   # 확인 한 번으로 폴더를 두 번 만들지 않는다
                        raise RegistryError(409, f"만든 폴더를 찾을 수 없습니다. 최종 경로를 다시 확인하세요: {c['path']}")
                    project = project or self.add(data, c["path"], **c["fields"])
            except RegistryError as e:
                if c["made"]:   # 자동으로 지우지 않는다
                    raise RegistryError(500, f"폴더는 만들었지만 등록하지 못했습니다. 폴더는 그대로 있습니다. 등록을 다시 시도하거나, 상위 폴더를 탐색 경로로 추가한 뒤 기존 폴더로 등록하세요: {c['path']} ({e})",
                                        created_path=str(c["path"]))
                raise
            finally:
                os.close(root)
            c["project"] = project
            return {"status": "created", "project": self.public(project)}


ACTIONS = {"register": Registry.register, "settings": Registry.settings, "update": Registry.update, "archive": Registry.archive,
           "restore": Registry.restore, "remove": Registry.remove, "opened": Registry.opened, "add-root": Registry.add_root,
           "remove-root": Registry.remove_root, "seen": Registry.seen, "check": Registry.check, "create-preview": Registry.preview_create,
           "create": Registry.create_empty_project}
