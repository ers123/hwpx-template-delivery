# Windows VM이 실제로 필요한 때 (macOS 사용자용 선택 안내)

Windows PC에 한글 2022 이상이 깔려 있으면 이 문서는 필요 없다. `scripts/hancom_finalize.py`를 그 PC에서 바로 쓴다.

**기본 절차에는 필요 없다.** 변환, 조사, 빌드, 한컴 Viewer 렌더, 내용·쪽 구성·서식 대조는 모두 macOS에서 된다(사례 3에서 확인). Viewer 렌더만 화면을 조작하므로 Mac이 비어 있을 때 사용자 허락을 받고 돌린다.

## Mac에서 확인되는 것

- 패키지 구조, ID 참조, 표 격자, 내용 완전성 (python-hwpx, lxml)
- HWP→HWPX 변환 (`convert-hwp.py`)
- 한컴 엔진의 쪽 나눔·글꼴·표 분할 (`render-viewer-pdf.sh`, 한컴 Viewer)
- 렌더 PDF의 내용·쪽 구성·서식 측정 (`check-render.py`, `measure-pdf.py`)
- 다른 편집기(BatiOffice)에서의 편집·저장·재열기

## 한글 편집기가 있어야만 확인되는 것

- 한글에서 경고 없이 열리고, 저장한 뒤 다시 열리는지. Viewer가 열어도 편집기가 거부하는 경우를 Viewer로는 배제하지 못한다.
- 네이티브 차트 개체의 데이터 편집. 양식의 차트가 그림이면 해당 없다.
- 차례·필드 새로 고침, 캡션 자동 번호 재계산.
- HWP(바이너리)로 다시 저장해 납품해야 하는 경우.
- 편집기와 Viewer의 쪽 나눔이 같은지. 쪽 아래 여유가 작은 문서에서 문제가 된다.

## 판단 순서

1. 위 목록에 해당하는 납품 조건이 없으면 VM을 만들지 않는다. 보고서의 "확인하지 못한 것"에 한글 편집기 미확인을 적는다.
2. 해당하면 VM보다 싼 방법부터 쓴다. 아래 셋은 이 프로젝트에서 시험하지 않았다.
   - 납품받는 쪽의 Windows 한글에서 열기 → 한 글자 수정 → 저장 → 재열기를 한 번 부탁한다.
   - 한컴독스 웹 편집기에서 열고 저장한다.
   - 한컴오피스 한글 Mac판을 쓴다.
3. 편집기 확인을 반복해야 하거나 COM 오토메이션으로 무인화해야 할 때 VM을 만든다.

## VM을 만들 때 (2026-11-20 구축 중, 동작 미검증)

구성: Mac(스킬) --scp/ssh--> Windows VM의 `C:\hwpx` --작업 프로그램(로그인 세션)--> 한글 COM(열기, 쪽수, PDF 저장, 다시 저장·재열기).
Mac 화면을 조작하지 않으므로 `render-viewer-pdf.sh`와 달리 사용자 허락 없이 돌릴 수 있다.

1. UTM에 Windows 11 ARM 설치(메모리 8GB, 4코어, 디스크 80GB, 네트워크 "공유 네트워크", 3D 가속 끔). Home판도 된다(SSH 서버는 Home에서도 동작).
2. UTM Guest Tools, 한글 설치. 한글을 한 번 직접 열어 라이선스 인증·첫 실행 창을 끝낸다.
3. Mac 공개키를 넘겨 관리자 PowerShell에서 `scripts/win/setup-windows.ps1 -MacPublicKey "<~/.ssh/id_ed25519.pub 내용>"` 실행: Python·pywin32, OpenSSH 서버(키 로그인만), `C:\hwpx`, 로그인 시 작업 프로그램 자동 시작.
4. 수동: 한컴 개발자 사이트의 보안 모듈(FilePathCheckerModule) 등록(스크립트가 명령을 출력), 자동 로그인, 절전 끔.
5. Mac `~/.ssh/config`에 `Host winvm` / `HostName <VM 주소 192.168.64.x>` / `User <윈도우 계정>`.
6. 시험: `scripts/legacy/render-windows.sh output.hwpx out.pdf --roundtrip` → `out.result.json`(한글 버전, 쪽수, 저장·재열기 결과)과 `out.resaved.hwpx`. `compare-hwpx.py`로 원본과 다시 저장본을 대조하고, `check-render.py`를 Viewer 렌더와 같은 방식으로 돌린다.

주의
- 한글 COM은 로그인된 데스크톱 세션에서만 동작한다. 그래서 작업 프로그램은 SSH가 아니라 로그온 작업으로 띄우고, SSH는 파일만 주고받는다.
- Windows on Arm에서 한글(x64)은 에뮬레이션으로 돈다. 설치 직후 열기·저장·PDF 출력부터 시험한다.
- 한컴은 오토메이션을 상업 목적으로 쓸 때 별도 승인을 안내한다. 판매 전에 이용 조건을 확인한다.

참고: [UTM Windows 설치](https://docs.getutm.app/guides/windows/), [UTM Guest Tools](https://docs.getutm.app/guest-support/windows/), [한컴 오토메이션](https://developer.hancom.com/en-us/hwpautomation)
