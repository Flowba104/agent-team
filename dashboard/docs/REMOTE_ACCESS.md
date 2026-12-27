# 밖에서 접속하기

집의 데스크탑(Windows + WSL)이 서버다. 폰과 노트북은 Tailscale로 들어온다. 공유기 포트는 열지 않는다.

```text
폰·노트북 ── Tailscale ──> Windows (tailscale serve) ──> 127.0.0.1:7778 ──> WSL 대시보드
                                                    └──> 127.0.0.1:2222 ──> WSL sshd (비상구)
```

- 대시보드는 `127.0.0.1`에만 열린다. 밖으로 내보내는 것은 Tailscale이고, 내 Tailscale 계정에 등록한 기기만 닿는다. 그 위에 접속 토큰을 한 번 더 묻는다.
- WSL의 기본 네트워크(NAT)를 그대로 쓴다. Windows에서 `localhost:7778`로 WSL 대시보드가 열리는 것은 이 PC에서 확인했다. 미러 네트워킹, `netsh portproxy`, 방화벽 규칙은 필요 없다.
- **Tailscale은 Windows에만 설치한다.** WSL 안에는 설치하지 않는다.
- Tailscale 주소로 로그인 화면이 열리는 것까지 PC에서 확인했다. 폰과 LTE로는 아래 6장의 "떠나기 전 테스트"에서 확인한다.

아래 명령에서 `<PC>`는 Tailscale에 보이는 데스크탑 이름, `<사용자>`는 WSL 사용자 이름이다.

## 1. Tailscale 설치

1. 데스크탑 Windows, 폰, 노트북에 [Tailscale](https://tailscale.com/download)을 설치하고 **같은 계정**으로 로그인한다. 계정에는 2단계 인증을 켠다.
2. 데스크탑: 작업 표시줄의 Tailscale 아이콘 → Preferences → **Run unattended**를 켠다. 로그인하지 않은 상태에서도 연결이 유지된다.
3. [관리 화면의 Machines](https://login.tailscale.com/admin/machines)에서 데스크탑의 `…` → **Disable key expiry**. 그대로 두면 180일 뒤 다시 로그인해야 하고, 밖에서는 할 수 없다.
4. HTTPS를 켜면 데스크탑 이름이 누구나 보는 인증서 기록에 남는다. 이름에 실명이 들어 있으면 Machines에서 먼저 바꾼다.

## 2. 대시보드 켜고 내보내기

WSL에서, 저장소 폴더로 가서:

```bash
tmux kill-session -t =dash7778     # --listen 없이 떠 있던 것을 끈다. 없으면 오류가 나도 된다
bash dashboard/boot.sh             # 팀, 대시보드(--listen), watchdog 중 꺼진 것만 켠다
cat ~/.config/control-center/access-token
```

마지막 줄이 접속 토큰이다. 비밀번호 관리 앱에 옮겨 둔다. 메신저나 메일로 보내지 않는다.

Windows PowerShell에서:

```powershell
tailscale serve --bg 7778
tailscale serve status
```

처음에는 HTTPS를 켜라는 링크가 나온다. 켜고 다시 실행한다. `status`에 나오는 `https://<PC>.<tailnet>.ts.net` 주소를 폰에서 열고 토큰을 넣는다. `--bg`로 켠 설정은 재부팅해도 남는다.

> `tailscale funnel`은 쓰지 않는다. 인터넷 전체에 공개된다.

토큰을 바꾸려면 `access-token` 파일을 지우고 `tmux kill-session -t =dash7778` 뒤 `bash dashboard/boot.sh`를 다시 실행한다. 로그인해 둔 기기는 모두 로그아웃된다. 폰을 잃어버렸으면 Tailscale 관리 화면에서 그 기기도 지운다.

### 메시지 보내기

에이전트를 눌러 상세 패널을 열고 아래 칸에 쓴다. `agt send`로 메일이 가고 답장도 메일 목록에 남는다. 에이전트가 승인·선택 창에 막혀 있거나 입력창에 쓰던 글이 있으면 보내기 버튼이 꺼지고 이유와 tmux 세션 이름이 나온다. 그때는 3장의 SSH로 들어가 직접 답한다.

보낸 뒤에는 `전달됨 → 읽음 → 답장` 단계가 보인다. 읽음은 에이전트의 세션 기록에서 확인되는 것만 말하고, 근거가 없으면 "읽음 확인 불가"다. 안 읽었다는 뜻이 아니다.

서버를 다시 켜도 로그인은 남는다. 로그인 화면에 "로그인이 풀렸습니다"가 나오면 토큰이 바뀌었거나 브라우저의 쿠키가 지워진 것이다.

## 3. 비상구: SSH로 tmux 보기

WSL 안의 sshd를 쓴다. Windows의 OpenSSH 서버로 들어가면 WSL을 열지 못하는 [알려진 제약](https://learn.microsoft.com/en-us/windows/wsl/store-release-notes#known-issues)이 있다.

1. 노트북과 폰에서 각각 키를 만든다. 노트북은 `ssh-keygen -t ed25519`, 폰은 Termius 같은 SSH 앱에서 만든다. 비밀 키는 만든 기기 밖으로 옮기지 않는다.
2. WSL에 두 기기의 **공개 키**를 넣는다.

   ```bash
   mkdir -p ~/.ssh && chmod 700 ~/.ssh
   echo '여기에 공개 키 한 줄' >> ~/.ssh/authorized_keys
   chmod 600 ~/.ssh/authorized_keys
   ```

3. WSL에 sshd를 설치한다. 설정을 먼저 넣고 설치해서 비밀번호 로그인이 열리는 순간이 없게 한다.

   ```bash
   sudo mkdir -p /etc/ssh/sshd_config.d
   printf '%s\n' 'Port 2222' 'ListenAddress 127.0.0.1' 'PasswordAuthentication no' \
     'KbdInteractiveAuthentication no' 'PermitRootLogin no' | sudo tee /etc/ssh/sshd_config.d/10-remote.conf
   sudo apt update && sudo apt install -y openssh-server
   sudo systemctl disable --now ssh.socket    # 소켓 방식이면 위의 포트 설정을 따르지 않을 수 있다
   sudo systemctl enable ssh && sudo systemctl restart ssh
   ss -ltn | grep 2222                        # 127.0.0.1:2222 한 줄이 나와야 한다
   ```

4. Windows PowerShell에서 `tailscale serve --bg --tcp=2222 tcp://localhost:2222`
5. 노트북과 폰에서 `ssh -p 2222 <사용자>@<PC>`

들어간 뒤:

```bash
tmux ls                                         # 떠 있는 창 목록
tmux attach -t "=agent-team-dev/main-claude"    # 그 에이전트의 화면. 글을 쓰면 그대로 입력된다
```

나올 때는 `Ctrl-b`를 누르고 `d`. **`Ctrl-c`나 `exit`는 에이전트를 끈다.** 화면만 볼 때는 `tmux attach -r`로 붙는다.

WSL이 통째로 멈추면 SSH도 안 된다. 그때를 위해 Windows 설정 → 시스템 → **원격 데스크톱**도 켜 둔다(Windows Pro). Tailscale이 켜진 노트북에서 `<PC>`로 접속해 PowerShell로 `wsl --shutdown` 뒤 `Start-ScheduledTask ControlCenterBoot`를 실행한다. 공유기에서 3389 포트는 열지 않는다.

## 4. 재부팅 자동 복구

Windows에 로그인하면 작업 스케줄러가 WSL을 깨우고 [`boot.sh`](../boot.sh)를 실행한다. `boot.sh`는 에이전트 팀(`agt start`), 대시보드(`--listen`), watchdog 순서로 켜고, 이미 떠 있는 것은 그대로 둔다. 자동 팀장 승계는 켜지 않는다. main은 이전 작업 컨텍스트(`context.md`)를 이어받는다.

1. 켤 프로젝트를 한 줄에 하나씩 적는다. 파일이 없으면 이 저장소만 켠다.

   ```bash
   mkdir -p ~/.config/control-center
   nano ~/.config/control-center/boot-projects     # 예: ~/projects/my-app
   ```

2. **관리자** PowerShell에서 등록한다. `-WhatIf`를 붙이면 등록하지 않고 내용만 보여 준다.

   ```powershell
   powershell -ExecutionPolicy Bypass -File \\wsl.localhost\Ubuntu\home\<사용자>\projects\agent-team-dev\dashboard\windows\register-task.ps1
   Start-ScheduledTask ControlCenterBoot
   ```

3. 기록은 `~/.config/control-center/boot.log`에 남는다. 지우려면 `Unregister-ScheduledTask ControlCenterBoot`.

작업은 창 없이 계속 떠 있는다. 그래야 WSL이 쉬는 동안 꺼지지 않는다. 이 방식은 **로그인해야** 돈다. 그래서 자동 로그인이 필요하다.

## 5. Windows 설정 체크리스트

- [ ] **절전 끄기**: 설정 → 시스템 → 전원 → 절전 "안 함". 최대 절전도 끈다: 관리자 PowerShell에서 `powercfg /hibernate off`
- [ ] **자동 로그인**: [Autologon](https://learn.microsoft.com/sysinternals/downloads/autologon)으로 켠다. PC 앞에 앉은 사람은 누구나 쓸 수 있게 되므로, 집에 다른 사람이 드나들면 켤지 먼저 정한다
- [ ] **업데이트 재시작 막기**: 설정 → Windows 업데이트 → 떠나기 직전에 업데이트를 모두 설치하고 재시작한 뒤 "업데이트 일시 중지"를 가장 길게. 고급 옵션에서 사용 시간도 넓게 잡는다. 완전히 막을 수는 없어서 자동 복구가 필요하다
- [ ] **BIOS 전원 복구**: `Restore on AC Power Loss`(제조사마다 이름이 다름)를 `Power On`으로. 정전 뒤 저절로 켜진다
- [ ] **BitLocker**: 부팅할 때 PIN을 묻게 해 두었으면 재부팅 뒤 멈춘다. `manage-bde -status`로 확인한다
- [ ] 공유기와 데스크탑은 가능하면 유선으로 연결한다

## 6. 떠나기 전 테스트

집에 있을 때, 폰의 **와이파이를 끄고 LTE로** 한다.

- [ ] 폰에서 대시보드 주소가 열리고 토큰을 넣으면 화면이 나온다
- [ ] Tailscale을 끈 폰에서는 열리지 않는다
- [ ] 폰에서 에이전트에게 메시지를 보내고 답장이 메일 목록에 나온다
- [ ] 폰과 노트북에서 SSH로 들어가 `tmux ls`가 나온다
- [ ] 노트북에서 원격 데스크톱이 열린다
- [ ] 데스크탑을 재시작하고 **손대지 않는다.** 5분 안에 폰에서 대시보드가 다시 열리고 에이전트가 모두 보인다. `boot.log` 마지막 줄이 "확인 끝 (실패 0)"이다
- [ ] 전원 플러그를 뽑았다 꽂아도 저절로 켜진다(작업을 저장하고 종료한 상태에서)
- [ ] 하룻밤 두고 다음 날 아침에도 LTE로 열린다

## 안 될 때

| 증상 | 볼 곳 |
| --- | --- |
| 주소가 아예 안 열림 | 폰의 Tailscale이 켜져 있는지, 관리 화면에서 데스크탑이 Connected인지 |
| 502 오류 | 대시보드가 꺼짐. SSH로 들어가 `bash dashboard/boot.sh` |
| 403 | 대시보드가 `--listen` 없이 떠 있음. 2장 처음부터 |
| 메시지는 갔는데 반응 없음 | `agt status`, 그다음 `tmux attach`로 화면 확인. 사용량 한도나 승인 대기일 수 있음 |
| SSH도 대시보드도 안 됨 | 원격 데스크톱으로 들어가 3장 마지막 문단 |
