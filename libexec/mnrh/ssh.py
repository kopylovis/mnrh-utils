import base64
import glob
import os
import plistlib
import re
import secrets
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
from mnrhlib import BAD, HOME, OK, WARN, confirm, git_versions, has_flag, paint, projects, run, tilde, version_key

args = sys.argv[1:]
PROVIDERS = {
    "github": {"title": "GitHub", "host": "github.com", "greet": r"Hi ([^!]+)!",
               "keys_page": "https://github.com/settings/ssh/new"},
    "gitlab": {"title": "GitLab", "host": "gitlab.com", "greet": r"Welcome to GitLab, @([^!]+)!",
               "keys_page": "https://gitlab.com/-/user_settings/ssh_keys"},
}
if has_flag(args, "-h", "--help") or (args and args[0] not in (*PROVIDERS, "status")):
    print("mnrh ssh                      меню с действиями (без терминала — то же, что status)")
    print("mnrh ssh status               ключи в ~/.ssh, какие загружены, кем они представляются GitHub и GitLab")
    print("mnrh ssh github               пошагово: аккаунт, в который вошёл gh (или войти в другой),")
    print("                              ключ, Связка, ~/.ssh/config, GitHub, подпись, Sourcetree (если есть)")
    print("mnrh ssh github <логин>       то же для указанного аккаунта без вопроса")
    print("                              подробнее: выпустить ключ, загрузить в Связку, прописать")
    print("                              в ~/.ssh/config, добавить в GitHub, подписывать им коммиты,")
    print("                              перевести репозитории аккаунта с HTTPS на SSH (спросит)")
    print("mnrh ssh gitlab [логин]       то же для GitLab: ключ добавляется через glab, а без него — копируется")
    print("                              в буфер, открывается страница SSH Keys и проверяется вход")
    print("   --alias github-work        имя хоста для второго аккаунта (первый получает github.com / gitlab.com)")
    print("   --no-sign                  не подписывать коммиты этим ключом")
    print("   --ask-passphrase           задать пароль самому; по умолчанию он случайный и живёт только в Связке")
    print("   -y                         не спрашивать про перевод репозиториев")
    sys.exit(0 if has_flag(args, "-h", "--help") else 2)

SSH = os.path.join(HOME, ".ssh")
CONFIG = os.path.join(SSH, "config")
LOADER_LABEL = "com.mnrh.ssh-keychain"
LOADER = os.path.join(HOME, "Library", "LaunchAgents", f"{LOADER_LABEL}.plist")
ALLOWED = os.path.join(HOME, ".config", "git", "allowed_signers")
SCOPES = "admin:public_key,admin:ssh_signing_key"
assume_yes = has_flag(args, "-y", "--yes")
P = PROVIDERS.get(args[0]) if args else None


def sh(cmd, env=None, inp=None, timeout=60):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, env=env, input=inp, timeout=timeout)
        return r.returncode, (r.stdout + r.stderr).strip()
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        return 1, str(e)


def fingerprint(path):
    out = run(["ssh-keygen", "-lf", path]).split()
    return out[1] if len(out) > 1 else ""


def in_agent(pub):
    # Пустой отпечаток (ssh-keygen не прочитал ключ) не должен совпадать с чем угодно.
    fp = fingerprint(pub)
    return bool(fp) and fp in run(["ssh-add", "-l"])


def public_from_private(key):
    """Строка открытого ключа из закрытого. Зашифрованный ключ OpenSSH хранит открытую часть без шифра."""
    code, out = sh(["ssh-keygen", "-y", "-P", "", "-f", key])
    if code == 0 and out.startswith(("ssh-", "ecdsa-", "sk-")):
        return out.splitlines()[0].strip()
    try:
        with open(key) as f:
            text = f.read()
        body = text.split("-----BEGIN OPENSSH PRIVATE KEY-----")[1].split("-----END OPENSSH PRIVATE KEY-----")[0]
        blob = base64.b64decode("".join(body.split()))
        magic = b"openssh-key-v1\0"
        if not blob.startswith(magic):
            return None
        pos = len(magic)

        def chunk():
            nonlocal pos
            size = struct.unpack(">I", blob[pos:pos + 4])[0]
            pos += 4 + size
            return blob[pos - size:pos]

        chunk(), chunk(), chunk()  # шифр, kdf, параметры kdf
        pos += 4  # число ключей
        public = chunk()
        kind = public[4:4 + struct.unpack(">I", public[:4])[0]].decode()
        return f"{kind} {base64.b64encode(public).decode()}"
    except (OSError, IndexError, ValueError, struct.error, UnicodeDecodeError):
        return None


def ensure_pub(key, pub):
    """Закрытый ключ есть, а .pub пропал: восстанавливаем, иначе дальше не сверить и не загрузить ключ."""
    if os.path.exists(pub):
        return
    line = public_from_private(key)
    if not line:
        sys.exit(f"Нет {tilde(pub)}, и из {tilde(key)} его не восстановить. Удали ключ или верни .pub и повтори.")
    with open(pub, "w") as f:
        f.write(line + "\n")
    print(f"{OK} Восстановлен открытый ключ {tilde(pub)}")


def identity(host, provider="github"):
    """Кем нас видит сервер: GitHub и GitLab здороваются по логину."""
    cmd = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=accept-new"]
    _, out = sh(cmd + [f"git@{host}"], timeout=20)
    m = re.search(PROVIDERS[provider]["greet"], out)
    return m.group(1) if m else None


def mnrh_blocks():
    """{хост: (провайдер, логин, ключ)} из блоков, которые записал mnrh."""
    try:
        text = open(CONFIG).read()
    except OSError:
        return {}
    found = {}
    for m in re.finditer(r"# mnrh ssh (github|gitlab) (\S+)\nHost (\S+)\n(.*?)# /mnrh ssh", text, re.S):
        key = re.search(r"IdentityFile (\S+)", m.group(4))
        found[m.group(3)] = (m.group(1), m.group(2), key.group(1) if key else "")
    return found


# ---------- состояние ----------

def status():
    loaded = run(["ssh-add", "-l"])
    blocks = mnrh_blocks()
    keys = sorted(p[:-4] for p in glob.glob(os.path.join(SSH, "*.pub")) if os.path.exists(p[:-4]))
    if not keys:
        print("В ~/.ssh ключей нет." + paint("   -> mnrh ssh github", "2"))
    else:
        print(paint("Ключи в ~/.ssh:", "1;34"))
        for k in keys:
            info = run(["ssh-keygen", "-lf", k + ".pub"]).split()
            bits, fp, kind = (info[0], info[1], info[-1].strip("()")) if len(info) >= 3 else ("?", "", "?")
            year = time.strftime("%Y", time.localtime(os.path.getmtime(k)))
            in_agent = "в агенте" if fp and fp in loaded else "не загружен"
            weak = kind == "RSA" and bits.isdigit() and int(bits) < 3072 or kind in ("DSA", "ECDSA")
            print(f"  {WARN if weak else ' '} {os.path.basename(k):<32} {kind} {bits}, {year}, {in_agent}")
    if blocks:
        print(f"\n{paint('Настроено через mnrh:', '1')}")
        for host, (prov, login, key) in blocks.items():
            who = identity(host, prov)
            mark = OK if who == login else BAD
            print(f"  {mark} git@{host} -> {who or 'не пускает'}" + ("" if who == login else f" (ожидался {login})")
                  + paint(f"   {key}", "2"))
    if not any(b[0] == "github" for b in blocks.values()):
        who = identity("github.com", "github")
        print(f"\ngit@github.com сейчас представляется как: {who or 'никто (ключа нет)'}"
              + paint("   -> mnrh ssh github", "2"))
    signing = run(["git", "config", "--global", "gpg.format"]).strip()
    if signing == "ssh":
        key = run(["git", "config", "--global", "user.signingkey"]).strip()
        on = run(["git", "config", "--global", "commit.gpgsign"]).strip() == "true"
        print(f"\nПодпись коммитов: {'включена' if on else 'настроена, но выключена'}, ключ {tilde(key)}")
    for host, path in re.findall(r"includeif\.hasconfig:remote\.\*\.url:git@([^:]+):\*/\*\*\.path (\S+)",
                                 run(["git", "config", "--global", "--get-regexp", "^includeif"]), re.I):
        print(f"  в репозиториях git@{host} — своим ключом ({tilde(path)})")
    st = [a for a in sourcetree_accounts() if "github" in a["host"] or "gitlab" in a["host"]] if sourcetree_app() else []
    if st:
        print("Sourcetree: " + ", ".join(
            f"{a['user']}@{a['host'].split('//')[-1]} ({'SSH' if a['ssh'] else 'HTTPS'})" for a in st))
    proto = run(["gh", "config", "get", "git_protocol", "-h", "github.com"]).strip()
    if proto:
        print(f"gh клонирует по: {proto}")


# ---------- выпуск ----------

def encrypted(key):
    return sh(["ssh-keygen", "-y", "-P", "", "-f", key])[0] != 0


def gh_env(login):
    token = run(["gh", "auth", "token", "-h", "github.com", "-u", login]).strip()
    if not token:
        return None
    env = dict(os.environ)
    env["GH_TOKEN"] = token
    return env


def drop_passphrase(key, passphrase):
    """Снять случайный пароль и загрузить ключ без него: пароль жил только в памяти, без Связки ключ — кирпич."""
    code, out = sh(["ssh-keygen", "-p", "-q", "-P", passphrase, "-N", "", "-f", key])
    if code != 0 and encrypted(key):
        sys.exit(f"{BAD} Не удалось снять пароль с {tilde(key)}: {out}. Удали ключ и повтори mnrh ssh {args[0]}.")
    sh(["ssh-add", key])


def add_to_keychain(key, passphrase):
    if passphrase is None:
        # Пароль задавал человек: спросить его может только терминал.
        if sys.stdin.isatty():
            subprocess.run(["ssh-add", "--apple-use-keychain", key])
        return
    with tempfile.TemporaryDirectory() as tmp:
        askpass = os.path.join(tmp, "askpass")
        with open(askpass, "w") as f:
            f.write('#!/bin/sh\nprintf "%s\\n" "$MNRH_SSH_PASS"\n')
        os.chmod(askpass, stat.S_IRWXU)
        env = dict(os.environ, SSH_ASKPASS=askpass, SSH_ASKPASS_REQUIRE="force", MNRH_SSH_PASS=passphrase,
                   DISPLAY=os.environ.get("DISPLAY", ":0"))
        code, out = sh(["ssh-add", "--apple-use-keychain", key], env=env, inp="")
    if code != 0:
        drop_passphrase(key, passphrase)
        print(f"{WARN} Не удалось добавить ключ в Связку ({out}), ключ оставлен без пароля.")
        return
    # Случайный пароль живёт только в Связке. Проверяем, что он там правда есть: выгружаем
    # ключ из агента и просим macOS загрузить его обратно. Если не вышло — снимаем пароль,
    # иначе ключ станет кирпичом.
    sh(["ssh-add", "-d", key + ".pub"])
    sh(["ssh-add", "--apple-load-keychain", "-q"])
    if in_agent(key + ".pub"):
        return
    drop_passphrase(key, passphrase)
    print(f"{WARN} Связка ключей не приняла пароль (так бывает не из Терминала), ключ оставлен без пароля.")


def write_block(host, login, key):
    block = (f"# mnrh ssh {args[0]} {login}\nHost {host}\n  HostName {P['host']}\n  User git\n"
             f"  IdentityFile {tilde(key)}\n  IdentitiesOnly yes\n  AddKeysToAgent yes\n  UseKeychain yes\n"
             "# /mnrh ssh\n")
    try:
        text = open(CONFIG).read()
    except OSError:
        text = ""
    new = re.sub(r"# mnrh ssh \S+ \S+\nHost " + re.escape(host) + r"\n.*?# /mnrh ssh\n\n?", "", text, flags=re.S)
    # В начало: у ssh побеждает первое найденное значение, так наш блок не перебьёт «Host *» ниже.
    new = block + "\n" + new
    if new == text:
        return False
    if text:
        shutil.copy2(CONFIG, CONFIG + ".mnrh-backup")
    os.makedirs(SSH, mode=0o700, exist_ok=True)
    with open(CONFIG, "w") as f:
        f.write(new)
    os.chmod(CONFIG, 0o600)
    return True


def install_loader():
    """Подгружать ключи из Связки в агент при входе: без этого подпись коммита до первого ssh не сработает."""
    if os.path.exists(LOADER):
        return
    os.makedirs(os.path.dirname(LOADER), exist_ok=True)
    with open(LOADER, "wb") as f:
        plistlib.dump({"Label": LOADER_LABEL, "ProgramArguments": ["/usr/bin/ssh-add", "--apple-load-keychain", "-q"],
                       "RunAtLoad": True}, f)
    subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", LOADER], capture_output=True)


def upload(login, pub, title):
    env = gh_env(login)
    if not env:
        print(f"{BAD} gh не знает аккаунт {login}: gh auth login, потом повтори mnrh ssh github {login}")
        return False
    material = " ".join(open(pub).read().split()[:2])
    done = True
    for kind, endpoint, scope in (("authentication", "user/keys", "admin:public_key"),
                                  ("signing", "user/ssh_signing_keys", "admin:ssh_signing_key")):
        if kind == "signing" and has_flag(args, "--no-sign"):
            continue
        code, out = sh(["gh", "api", endpoint, "--paginate", "--jq", ".[].key"], env=env)
        if code != 0 and sys.stdin.isatty():
            print(f"У gh нет права добавлять ключи в {login}. Сейчас gh покажет код и откроет GitHub —")
            print("подтверди там доступ, дальше продолжу сам.")
            subprocess.run(["gh", "auth", "refresh", "-h", "github.com", "-u", login, "-s", SCOPES])
            env = gh_env(login) or env
            code, out = sh(["gh", "api", endpoint, "--paginate", "--jq", ".[].key"], env=env)
        if code != 0:
            print(f"{WARN} Нет права {scope} у gh для {login}. Запусти в Терминале: mnrh ssh github {login}")
            print(f"  (или вручную: gh auth refresh -h github.com -u {login} -s {SCOPES})")
            return False
        if material in out:
            print(f"{OK} В GitHub уже есть ключ ({'вход' if kind == 'authentication' else 'подпись'})")
            continue
        code, out = sh(["gh", "ssh-key", "add", pub, "--title", title, "--type", kind], env=env)
        if code != 0:
            print(f"{BAD} GitHub не принял ключ ({kind}): {out}")
            done = False
        else:
            print(f"{OK} Ключ добавлен в GitHub ({'вход' if kind == 'authentication' else 'подпись коммитов'})")
    return done


def upload_gitlab(login, pub, host, title):
    """GitLab: через glab, если он вошёл; иначе ключ в буфер, страница SSH Keys и проверка входа."""
    if identity(host, "gitlab") == login:
        print(f"{OK} В GitLab ключ уже есть: git@{host} входит как {login}")
        return True
    if shutil.which("glab") and sh(["glab", "auth", "status"])[0] == 0:
        for extra in (["--usage-type", "auth_and_signing"], []):
            code, out = sh(["glab", "ssh-key", "add", pub, "--title", title, *extra])
            if code == 0:
                print(f"{OK} Ключ добавлен в GitLab через glab (вход и подпись)")
                return identity(host, "gitlab") == login
        print(f"{WARN} glab не добавил ключ: {out}")
    subprocess.run(["pbcopy"], input=open(pub).read().strip(), text=True)
    print(f"Ключ скопирован в буфер. На странице GitLab, которая сейчас откроется (войди как {login}):")
    print("  Add new key → вставь в поле Key (⌘V) → Usage type: Authentication & Signing → Add key")
    if not sys.stdin.isatty():
        print(f"  {P['keys_page']}\n  Потом повтори в Терминале: mnrh ssh gitlab {login}")
        return False
    run(["open", P["keys_page"]])
    for attempt in range(3):
        input("Нажми Enter, когда добавишь... ")
        who = identity(host, "gitlab")
        if who == login:
            print(f"{OK} GitLab принял ключ: git@{host} входит как {login}")
            return True
        print(f"{WARN} Пока " + (f"входит как {who}" if who else "не пускает") + " — проверь, что ключ добавлен в "
              f"аккаунт {login}" + (", и нажми Enter ещё раз" if attempt < 2 else ""))
    return False


def setup_signing_for_host(host, login, pub):
    """Подпись в репозиториях с remote на этом хосте — своим ключом, через includeIf в ~/.gitconfig."""
    path = os.path.join(HOME, ".config", "git", f"mnrh-{args[0]}-{login}.gitconfig")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(f"# mnrh ssh {args[0]} {login}: подпись в репозиториях git@{host}\n"
                f"[user]\n\tsigningkey = {pub}\n[gpg]\n\tformat = ssh\n"
                f"[gpg \"ssh\"]\n\tallowedSignersFile = {ALLOWED}\n"
                "[commit]\n\tgpgsign = true\n[tag]\n\tgpgsign = true\n")
    # Битый файл в includeIf ломает git во всех репозиториях — проверяем до подключения.
    if sh(["git", "config", "-f", path, "--list"])[0] != 0:
        os.unlink(path)
        print(f"{BAD} Файл подписи получился некорректным, не подключаю. Это ошибка mnrh.")
        return
    add_allowed_signer(pub)
    subprocess.run(["git", "config", "--global", f"includeIf.hasconfig:remote.*.url:git@{host}:*/**.path", path])
    email = run(["git", "config", "--global", "user.email"]).strip()
    print(f"{OK} В репозиториях git@{host} коммиты подписываются ключом {login} ({tilde(path)})")
    if email:
        print(paint(f"  «Verified» в {P['title']} будет, если {email} подтверждён в аккаунте {login}.", "2"))


def add_allowed_signer(pub):
    email = run(["git", "config", "--global", "user.email"]).strip()
    if not email:
        return
    os.makedirs(os.path.dirname(ALLOWED), exist_ok=True)
    line = f"{email} {' '.join(open(pub).read().split()[:2])}\n"
    try:
        existing = open(ALLOWED).read()
    except OSError:
        existing = ""
    if line not in existing:
        with open(ALLOWED, "a") as f:
            # Без перевода строки в конце файла новая запись приклеилась бы к последней.
            f.write(("\n" if existing and not existing.endswith("\n") else "") + line)


def old_gits():
    return [(p, v) for p, v in git_versions() if version_key(v) < [2, 34]]


def setup_signing(login, pub):
    old = old_gits()
    if old:
        # git до 2.34 не знает gpg.format ssh и из-за него перестаёт читать ~/.gitconfig целиком.
        print(f"{WARN} Подпись не включаю: git старше 2.34 не понимает SSH-подпись и сломается целиком.")
        for path, v in old:
            print(f"  {path}: git {v}")
        if os.path.exists("/usr/local/git/uninstall.sh"):
            print(paint("  Это старый установщик git-osx-installer. Убрать: sudo /usr/local/git/uninstall.sh,", "2"))
            print(paint("  после этого работает системный git, и mnrh ssh github включит подпись.", "2"))
        return
    email = run(["git", "config", "--global", "user.email"]).strip()
    for k, v in (("gpg.format", "ssh"), ("user.signingkey", pub), ("commit.gpgsign", "true"),
                 ("tag.gpgsign", "true"), ("gpg.ssh.allowedSignersFile", ALLOWED)):
        subprocess.run(["git", "config", "--global", k, v])
    add_allowed_signer(pub)
    print(f"{OK} Коммиты и теги подписываются этим ключом (для {email or 'user.email не задан!'})")
    if email:
        print(paint(f"  «Verified» на GitHub будет, если {email} подтверждён в аккаунте {login}.", "2"))


def switch_remotes(login, host):
    todo = []
    for proj in projects():
        url = run(["git", "-C", proj, "remote", "get-url", "origin"]).strip()
        m = re.match(r"https://" + re.escape(P["host"]) + r"/(.+)/([^/]+?)(?:\.git)?/?$", url)
        if m and m.group(1).split("/")[0].lower() == login.lower():
            todo.append((proj, f"git@{host}:{m.group(1)}/{m.group(2)}.git"))
    if not todo:
        print("Репозиториев аккаунта на HTTPS в папке проектов нет.")
        return
    print(f"\nРепозитории {login} на HTTPS:")
    for proj, url in todo:
        print(f"  {os.path.basename(proj):<28} -> {url}")
    if not assume_yes and not sys.stdin.isatty():
        print(f"Перевести: mnrh ssh {args[0]} {login} -y")
        return
    if not confirm("Перевести их на SSH?", assume_yes):
        print("Оставил как есть.")
        return
    changed = 0
    for proj, url in todo:
        code, _ = sh(["git", "-C", proj, "remote", "set-url", "origin", url])
        if not code and run(["git", "-C", proj, "remote", "get-url", "origin"]).strip() == url:
            changed += 1
        else:
            print(f"{BAD} Не удалось подтвердить origin · {os.path.basename(proj)}")
    print(f"Переведено {changed} из {len(todo)}")
    if changed != len(todo):
        sys.exit(1)


ST_IDS = ("com.torusknot.SourceTreeNotMAS", "com.torusknot.SourceTree")
ST_ACCOUNTS = os.path.join(HOME, "Library", "Application Support", "SourceTree", "hostingservices_new.plist")


def sourcetree_app():
    for path in ("/Applications/Sourcetree.app", os.path.join(HOME, "Applications", "Sourcetree.app")):
        if os.path.isdir(path):
            return path
    for bundle_id in ST_IDS:
        found = run(["mdfind", f"kMDItemCFBundleIdentifier == '{bundle_id}'"], timeout=10).splitlines()
        if found:
            return found[0]
    return None


def sourcetree_accounts():
    """Аккаунты Sourcetree только для чтения: [{host, user, ssh_key}]. Файл — его внутренний NSKeyedArchiver."""
    try:
        with open(ST_ACCOUNTS, "rb") as f:
            objs = plistlib.load(f)["$objects"]
    except Exception:
        return []

    def val(x):
        v = objs[x.data] if isinstance(x, plistlib.UID) else x
        if isinstance(v, dict) and "NS.relative" in v:
            return val(v["NS.relative"])
        if isinstance(v, dict) and "baseURL" in v:
            return val(v["baseURL"])
        return v

    found = []
    for o in objs:
        if isinstance(o, dict) and "protocol" in o and "credential" in o:
            cred = val(o["credential"])
            user = val(cred.get("username")) if isinstance(cred, dict) else ""
            proto = val(o["protocol"])
            found.append({"host": str(val(o.get("host"))), "user": str(user or ""),
                          # 0 — HTTPS, 1 — SSH (так Sourcetree пишет выбор из поля Protocol)
                          "ssh": proto == 1 or proto is True})
    return found


def sourcetree_step(login, app):
    # Sourcetree для Mac не выбирает ключ: в окне аккаунта всегда написано id_rsa.pub, а git он
    # запускает через системный OpenSSH, и тот берёт ключ из ~/.ssh/config (шаг 3). Остаётся только
    # переключить аккаунт на SSH, чтобы новые клоны шли по SSH.
    def mine():
        return next((a for a in sourcetree_accounts()
                     if args[0] in a["host"] and a["user"].lower() == login.lower()), None)

    acc = mine()
    if acc and acc["ssh"]:
        print(f"{OK} Аккаунт {login} в Sourcetree работает по SSH")
    else:
        if not acc and args[0] == "gitlab":
            # Для GitLab.com Sourcetree умеет только Private Token. Права read_api хватает: он только читает список.
            token_page = "https://gitlab.com/-/user_settings/personal_access_tokens?name=Sourcetree&scopes=read_api"
            print(f"В Sourcetree нет аккаунта {login}. Для GitLab он входит только по токену:")
            print(f"  1. Создай токен (страница откроется с именем Sourcetree и правом read_api) → скопируй его")
            print(f"  2. Sourcetree → Settings → Accounts → Add… → Host: GitLab.com, Username: {login},")
            print(f"     Private Token: вставь, Protocol: SSH → Save")
            print(paint("  Это необязательно: git работает и без аккаунта, он нужен только для списка репозиториев в Sourcetree.", "2"))
            if sys.stdin.isatty():
                run(["open", token_page])
                run(["open", "-a", app])
                input("Нажми Enter, когда сохранишь... ")
                acc = mine()
                print(f"{OK} Аккаунт {login} в Sourcetree работает по SSH" if acc and acc["ssh"]
                      else f"{WARN} Пока не вижу аккаунт {login}: Sourcetree пишет настройки при закрытии окна настроек")
            else:
                print(f"  {token_page}")
            return
        if not acc:
            print(f"В Sourcetree нет аккаунта {login}: Settings → Accounts → Add… → Host: {P['title']}, Auth Type: OAuth,")
            print(f"  Protocol: SSH → Connect Account → войди как {login} → Save")
        else:
            print(f"В Sourcetree: Settings → Accounts → {login} → Edit → Protocol: SSH → Save")
            print(paint("  Connect Account не нажимай: после входа Sourcetree считает правку новым аккаунтом и пишет\n"
                        "  «You already have a similar account». Если так случилось — Cancel и заново только Protocol.", "2"))
        if sys.stdin.isatty():
            run(["open", "-a", app])
            input("Нажми Enter, когда сохранишь... ")
            acc = mine()
            print(f"{OK} Аккаунт {login} в Sourcetree работает по SSH" if acc and acc["ssh"]
                  else f"{WARN} Пока не вижу SSH у {login}: Sourcetree пишет настройки при закрытии окна настроек")
    print(paint("  В окне аккаунта будет написано «SSH Key: id_rsa.pub» — это надпись, а не выбор: Sourcetree для Mac\n"
                "  всегда показывает id_rsa. Git в нём идёт через системный ssh и берёт ключ из ~/.ssh/config.", "2"))
    others = sorted({a["user"] for a in sourcetree_accounts()
                     if args[0] in a["host"] and a["user"].lower() != login.lower()})
    if others:
        print(f"{WARN} Ещё аккаунты {P['title']} в Sourcetree: {', '.join(others)}. Если не нужны — Remove там же.")


STEPS = ["ключ", "Связка ключей и агент", "~/.ssh/config", P["title"] if P else "", "подпись коммитов",
         "проверка и репозитории", "Sourcetree"]


def step(n):
    print(f"\n{paint(f'Шаг {n}/{len(STEPS)}: {STEPS[n - 1]}', '1')}")


def ask_yes(question):
    return input(f"{question} [Y/n] ").strip().lower() in ("", "y", "yes", "д", "да")


def gh_login_now():
    """Вход в GitHub через браузер: какой аккаунт выберешь там, тот и настраиваем."""
    print("Сейчас gh покажет код и откроет GitHub: войди в нужный аккаунт.")
    r = subprocess.run(["gh", "auth", "login", "-h", "github.com", "--web", "--git-protocol", "ssh",
                        "--skip-ssh-key", "-s", SCOPES])
    if r.returncode != 0:
        sys.exit("Вход в GitHub не завершён.")
    return run(["gh", "api", "user", "--jq", ".login"]).strip()


def glab_user():
    code, out = sh(["glab", "api", "user"])
    m = re.search(r'"username"\s*:\s*"([^"]+)"', out) if code == 0 else None
    return m.group(1) if m else None


def choose_login(explicit):
    if explicit:
        return explicit
    if args[0] == "gitlab":
        tty = sys.stdin.isatty() and not assume_yes
        if shutil.which("glab"):
            current = glab_user()
            if current and (not tty or ask_yes(f"glab вошёл в GitLab как {current}. Настраиваем его?")):
                return current
            if tty and ask_yes("Войти в GitLab через glab (браузер)? Тогда ключ добавится сам"):
                subprocess.run(["glab", "auth", "login", "--hostname", "gitlab.com", "--web", "--git-protocol", "ssh"])
                current = glab_user()
                if current and ask_yes(f"Вошёл как {current}. Настраиваем его?"):
                    return current
                if current:
                    sys.exit("Выйди в браузере из этого аккаунта GitLab, войди в нужный и повтори: glab auth login")
        if not sys.stdin.isatty():
            sys.exit("Укажи логин: mnrh ssh gitlab <логин>")
        login = input("Логин в GitLab (как в адресе профиля gitlab.com/<логин>): ").strip().lstrip("@")
        if not login:
            sys.exit("Логин не указан.")
        return login
    if not shutil.which("gh"):
        sys.exit("Нужен GitHub CLI: brew install gh (или укажи логин: mnrh ssh github <логин>)")
    current = run(["gh", "api", "user", "--jq", ".login"]).strip()
    tty = sys.stdin.isatty() and not assume_yes
    if current and (not tty or ask_yes(f"gh вошёл в GitHub как {current}. Настраиваем его?")):
        return current
    if not tty:
        sys.exit("gh не вошёл в GitHub. Запусти в Терминале: mnrh ssh github")
    login = gh_login_now()
    if not login:
        sys.exit("Не удалось узнать, в какой аккаунт выполнен вход.")
    return login


def setup():
    rest, explicit = args[1:], None
    for i, a in enumerate(rest):
        if not a.startswith("-") and (i == 0 or rest[i - 1] != "--alias"):
            explicit = a
            break
    login = choose_login(explicit)
    st_app = sourcetree_app()
    if not st_app:
        STEPS.remove("Sourcetree")
    blocks = mnrh_blocks()
    host = None
    if "--alias" in args:
        if args.index("--alias") + 1 >= len(args):
            sys.exit("mnrh ssh: после --alias нужно имя хоста")
        host = args[args.index("--alias") + 1]
    if not host:
        owner = blocks.get(P["host"], (args[0], login))[1]
        host = P["host"] if owner == login else f"{args[0]}-{login.lower()}"
        if host != P["host"]:
            print(f"{WARN} {P['host']} уже закреплён за {owner}, поэтому {login} получит отдельный хост {host}.")
            print(paint(f"  Если {login} теперь основной: mnrh ssh {args[0]} {login} --alias {P['host']}", "2"))
            if sys.stdin.isatty() and not assume_yes and not ask_yes("Продолжить так?"):
                sys.exit("Отменено.")
    key = os.path.join(SSH, f"{args[0]}_{login}_ed25519")
    pub = key + ".pub"
    machine = socket.gethostname().split(".")[0]
    print(f"Настройка SSH для {P['title']} {login} (хост {host})")

    step(1)
    if os.path.exists(key):
        print(f"{OK} Ключ уже есть: {tilde(key)}")
        ensure_pub(key, pub)
        passphrase = ""
        if not encrypted(key) and not has_flag(args, "--ask-passphrase"):
            # Прошлый раз Связка не приняла пароль (например, запуск был не из терминала). Пробуем снова.
            fresh = secrets.token_urlsafe(32)
            if sh(["ssh-keygen", "-p", "-q", "-P", "", "-N", fresh, "-f", key])[0] == 0:
                passphrase = fresh
                sh(["ssh-add", "-d", pub])
            elif encrypted(key):
                # ssh-keygen упал, но файл уже перезаписан: вернуть как было.
                drop_passphrase(key, fresh)
    else:
        os.makedirs(SSH, mode=0o700, exist_ok=True)
        comment = f"{login}@{args[0]} {machine} mnrh {time.strftime('%Y-%m-%d')}"
        if has_flag(args, "--ask-passphrase"):
            if not sys.stdin.isatty():
                sys.exit("--ask-passphrase работает только в терминале")
            subprocess.run(["ssh-keygen", "-t", "ed25519", "-C", comment, "-f", key], check=True)
            passphrase = None
        else:
            passphrase = secrets.token_urlsafe(32)
            code, out = sh(["ssh-keygen", "-q", "-t", "ed25519", "-C", comment, "-f", key, "-N", passphrase])
            if code != 0:
                sys.exit(f"ssh-keygen не справился: {out}")
        print(f"{OK} Выпущен ключ ed25519: {tilde(key)}")

    step(2)
    if passphrase:
        # Случайный пароль только что поставлен: он должен попасть в Связку, иначе add_to_keychain его снимет.
        add_to_keychain(key, passphrase)
    elif not in_agent(pub):
        if passphrase == "":
            # Ключ был раньше: пароль уже в Связке, просто подгружаем.
            sh(["ssh-add", "--apple-load-keychain", "-q"])
            if not in_agent(pub) and not encrypted(key):
                sh(["ssh-add", key])
        else:
            add_to_keychain(key, passphrase)
    if not in_agent(pub):
        print(f"{WARN} Ключ не загрузился в агент: ssh-add --apple-use-keychain {tilde(key)}")
    elif encrypted(key):
        print(f"{OK} Ключ в агенте, пароль в Связке ключей")
    else:
        print(f"{WARN} Ключ в агенте, но без пароля. Запусти mnrh ssh {args[0]} {login} в Терминале — поставлю пароль в Связку")
    install_loader()

    step(3)
    if write_block(host, login, key):
        print(f"{OK} Host {host} -> {tilde(key)} (копия старого: config.mnrh-backup)")
    else:
        print(f"{OK} Host {host} уже смотрит на {tilde(key)}")

    step(4)
    if args[0] == "github":
        uploaded = upload(login, pub, f"{machine} (mnrh)")
    else:
        uploaded = upload_gitlab(login, pub, host, f"{machine} (mnrh)")

    step(5)
    if has_flag(args, "--no-sign"):
        print("Пропускаю: --no-sign")
    elif not uploaded:
        print(f"Пропускаю, пока ключа нет в {P['title']}: иначе коммиты были бы с пометкой Unverified.")
    elif old_gits():
        setup_signing(login, pub)  # объяснит, какой git мешает
    elif args[0] == "github" and host == "github.com":
        setup_signing(login, pub)
    else:
        setup_signing_for_host(host, login, pub)

    step(6)
    who = identity(host, args[0]) if uploaded else None
    if who == login:
        print(f"{OK} Проверка: git@{host} входит как {who}")
        if host == "github.com" and args[0] == "github":
            subprocess.run(["gh", "config", "set", "git_protocol", "ssh", "-h", "github.com"], capture_output=True)
        switch_remotes(login, host)
    elif uploaded:
        sys.exit(f"{BAD} git@{host} входит как {who or 'никто'}, а не {login}. mnrh ssh status покажет подробности.")
    else:
        print(f"Пропускаю, пока ключа нет в {P['title']}.")

    if st_app:
        step(7)
        sourcetree_step(login, st_app)
    if host != P["host"]:
        print(f"Клонировать этим аккаунтом: git clone git@{host}:<владелец>/<репо>.git")


if __name__ == "__main__":
    setup() if P else status()
