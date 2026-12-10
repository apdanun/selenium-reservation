from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import NoAlertPresentException, UnexpectedAlertPresentException
from datetime import datetime
import random
import time
import pytz
import subprocess
import os
import sys
import shutil
import argparse
import re
from telegram_notifier import send_telegram

IS_WINDOWS = sys.platform.startswith('win')
IS_MAC = sys.platform == 'darwin'
if IS_WINDOWS:
    # 윈도우 콘솔(cp949)에서 한글/이모지 출력 때문에 죽지 않도록
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

# ===================== 설정 =====================
# 예약 사이트 열기
# 내곡 217811
# 양재 210031
BIZ_URL = 'https://m.booking.naver.com/booking/10/bizes/217811/items'
# 예약할 날짜 - 앞에서부터 순서대로 시도
DATES = [
    '2027-01-12',
    '2027-01-28',
    '2027-01-07',
    '2027-01-13',
    '2027-01-21',
]
# 코트(item id, BIZ_URL 뒤에 붙는 값) - 날짜마다 앞에서부터 시도하고, 한 코트라도 성공하면 다음 날짜로
COURTS = [
    '8263103',
    '8175163',
    '8263128',
    '8263134',
    '8263149',
    '8263143'
]

# 우선순위 희망 시간대 (시작시, 끝시) - 이 슬롯들을 먼저 시도하고, 없으면 나머지 시간대 순차 탐색
# 6 = 6시
PREFERRED_SLOTS = [
    (19,21),
    (18,20)
]
SLOT_HOURS = 2      # 연속 예약 시간 수
RANGE_START = 18         # 내가 실제로 탐색을 시작할 시간
RANGE_END = 19      # 전체 예약 가능 끝 시간 (17시 시작 슬롯까지 → 17~19)
EXCLUDE_HOURS = set(range(11, 13))  # 제외할 시간 (11시, 12시 → 점심시간)

# 예약 시작 시각 (서울 시간) - 이 시각 0~10초 사이에 새로고침 후 예약 시작
# 9 -> 9시
RUN_HOUR = 9
# 0 -> 0분. 정각
RUN_MINUTE = 0

# "이미 예약됨" 같은 안내가 뜨면 기다리지 않고 바로 실패 처리할 문구 (알림창/팝업 안의 글자에 하나라도 포함되면 감지)
TAKEN_KEYWORDS = ['이미', '다른 사용자', '마감', '예약할 수 없', '예약이 불가', '선택할 수 없']
# 위 문구가 있어도 이 문구가 들어 있으면 정상 진행 안내로 보고 무시 (예: 네이버페이 이동 로딩 팝업)
NOT_TAKEN_KEYWORDS = ['네이버페이로 이동', '결제진행', '결제 진행', '로딩']

# 테스트용: True 면 "동의하고 결제하기" 화면까지만 가고 버튼은 누르지 않는다 (실제 예약 시 False 로)
DRY_RUN = False

# Chrome 실행 파일 경로. None 이면 OS 별 기본 설치 경로에서 자동으로 찾는다
CHROME_PATH = None

# Chrome 디버깅 포트 / 로그인 정보 폴더. 여러 개 동시 실행 시 --port 옵션으로 실행마다 다르게 준다
# 9222 는 다른 앱(QueryPie 등 Chrome 기반 앱)이 자주 쓰는 포트라 피한다
CHROME_PORT = 9333
CHROME_PROFILE = None  # None 이면 기본 포트(CHROME_PORT) → chromeCookie, --port 로 바꾼 포트 → chromeCookie_<포트>
# ===============================================

# --time 으로 시간대를 주면 그 시간대만 시도 (False 면 PREFERRED_SLOTS 다음에 RANGE 범위의 나머지도 시도)
SLOTS_ONLY = False

def parse_slot(text):
    """'19-21' → (19, 21). 형식이 틀리면 원래 문자열을 그대로 돌려줘서 validate_config 가 오류로 알려주게 한다."""
    m = re.fullmatch(r'(\d{1,2})\s*[-~]\s*(\d{1,2})', text)
    return (int(m.group(1)), int(m.group(2))) if m else text

def apply_args():
    """실행 옵션으로 위 설정 일부를 덮어쓴다. 옵션을 안 주면 위 설정값 그대로.
    예) python3 reservation.py --port 9223 --dates 2027-11-22,2027-11-29 --courts 8081115 --time 19-21,18-20"""
    global DATES, COURTS, CHROME_PORT, CHROME_PROFILE, PREFERRED_SLOTS, SLOTS_ONLY
    default_port = CHROME_PORT
    parser = argparse.ArgumentParser(description='네이버 예약 자동화')
    parser.add_argument('--port', type=int, help=f'Chrome 디버깅 포트 (기본 {CHROME_PORT})')
    parser.add_argument('--profile', help='Chrome 로그인 정보 폴더 이름/경로 (기본: 포트에 따라 자동)')
    parser.add_argument('--dates', help='예약할 날짜, 쉼표로 구분 (예: 2027-11-07,2027-11-14)')
    parser.add_argument('--courts', help='코트 id, 쉼표로 구분 (예: 8081115,8081105)')
    parser.add_argument('--time', help='시도할 시간대 시작-끝, 쉼표로 구분, 앞에서부터 순서대로 (예: 19-21,18-20). '
                                        '주면 이 시간대만 시도하고 RANGE 범위의 나머지 시간대는 시도하지 않음')
    args = parser.parse_args()
    split = lambda v: [x.strip() for x in v.split(',') if x.strip()]
    if args.port is not None:
        CHROME_PORT = args.port
    if args.profile:
        CHROME_PROFILE = args.profile
    if args.dates:
        DATES = split(args.dates)
    if args.courts:
        COURTS = split(args.courts)
    if args.time:
        PREFERRED_SLOTS = [parse_slot(x) for x in split(args.time)]
        SLOTS_ONLY = True
    if not CHROME_PROFILE:
        CHROME_PROFILE = 'chromeCookie' if CHROME_PORT == default_port else f'chromeCookie_{CHROME_PORT}'

apply_args()

def validate_config():
    """설정값 실수(쉼표 누락, 날짜/시간 형식 오류 등)를 Chrome 실행 전에 잡는다. 문제가 있으면 목록을 출력하고 종료."""
    errors = []
    if not DATES:
        errors.append("DATES 가 비어 있습니다")
    for d in DATES:
        try:
            datetime.strptime(d, '%Y-%m-%d')
            if len(d) != 10:
                raise ValueError
        except (TypeError, ValueError):
            errors.append(f"DATES 형식 오류: {d!r} (YYYY-MM-DD, 쉼표 누락 확인)")
    if len(set(DATES)) != len(DATES):
        errors.append("DATES 에 중복된 날짜가 있습니다")
    if not COURTS:
        errors.append("COURTS 가 비어 있습니다")
    for c in COURTS:
        if not (isinstance(c, str) and c.isdigit() and 5 <= len(c) <= 9):
            errors.append(f"COURTS 형식 오류: {c!r} (숫자 id, 쉼표 누락 확인)")
    for slot in PREFERRED_SLOTS:
        if not (isinstance(slot, tuple) and len(slot) == 2 and all(isinstance(h, int) for h in slot)):
            errors.append(f"시간대 형식 오류: {slot!r} (설정은 (19, 21), --time 은 19-21 형태)")
        elif slot[1] - slot[0] != SLOT_HOURS:
            errors.append(f"PREFERRED_SLOTS {slot} 가 SLOT_HOURS({SLOT_HOURS}시간)와 맞지 않습니다")
        elif not (0 <= slot[0] < slot[1] <= 24):
            errors.append(f"PREFERRED_SLOTS 시간 범위 오류: {slot}")
    if not (0 <= RANGE_START <= RANGE_END <= 23):
        errors.append(f"RANGE_START({RANGE_START}) / RANGE_END({RANGE_END}) 범위 오류")
    if not (0 <= RUN_HOUR <= 23 and 0 <= RUN_MINUTE <= 59):
        errors.append(f"RUN_HOUR({RUN_HOUR}) / RUN_MINUTE({RUN_MINUTE}) 범위 오류")
    if not (1024 <= CHROME_PORT <= 65535):
        errors.append(f"포트 범위 오류: {CHROME_PORT} (1024~65535)")
    if not isinstance(DRY_RUN, bool):
        errors.append(f"DRY_RUN 은 True / False 여야 합니다: {DRY_RUN!r}")

    if errors:
        print("설정 오류가 있어 실행하지 않습니다:")
        for e in errors:
            print(f"  - {e}")
        raise SystemExit(1)
    print(f"설정 확인 완료: 날짜 {len(DATES)}개, 코트 {len(COURTS)}개, DRY_RUN={DRY_RUN}, 시작 {RUN_HOUR:02d}:{RUN_MINUTE:02d}")
    print(f"  Chrome 포트 {CHROME_PORT}, 프로필 {CHROME_PROFILE}")
    print(f"  날짜: {', '.join(DATES)}")
    print(f"  코트: {', '.join(COURTS)}")
    slot_text = ', '.join(f'{a}~{b}시' for a, b in PREFERRED_SLOTS)
    print(f"  시간대: {slot_text}" + ("" if SLOTS_ONLY else f" → 이후 {RANGE_START}~{RANGE_END}시 시작 나머지 시간대"))

class _TeeLog:
    """콘솔 출력을 그대로 보여주면서 로그 파일에도 남긴다. 매초 찍히는 대기 줄은 파일에서 뺀다."""
    _SKIP = re.compile(r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+\+09:00|현재 시간: .* 대기 중\.\.\.)$')

    def __init__(self, stream, file):
        self.stream = stream
        self.file = file
        self.buf = ''

    def write(self, text):
        self.stream.write(text)
        self.buf += text
        while '\n' in self.buf:
            line, self.buf = self.buf.split('\n', 1)
            if not self._SKIP.match(line):
                stamp = datetime.now().strftime('%H:%M:%S.%f')[:-3]
                self.file.write(f'[{stamp}] {line}\n')
                self.file.flush()
        return len(text)

    def flush(self):
        self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)

def start_file_log():
    """logs/ 폴더에 실행마다 로그 파일을 남긴다 (gitignore 대상)."""
    try:
        log_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'logs')
        os.makedirs(log_dir, exist_ok=True)
        path = os.path.join(log_dir, f"reservation_{datetime.now():%Y%m%d_%H%M%S}_port{CHROME_PORT}.log")
        f = open(path, 'a', encoding='utf-8')
    except Exception as e:
        print(f"로그 파일 생성 실패({type(e).__name__}) - 콘솔에만 출력")
        return
    sys.stdout = _TeeLog(sys.stdout, f)
    sys.stderr = _TeeLog(sys.stderr, f)  # 오류(Traceback)도 파일에 남김
    print(f"로그 파일: {path}")

start_file_log()
validate_config()
 
# 실행파일 경로로 크롬 실행 (이미 실행 중이면 건너뜀)
import socket
def is_port_open(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(('127.0.0.1', port)) == 0

def find_chrome():
    """OS 별 Chrome 실행 파일 경로를 찾는다."""
    if CHROME_PATH:
        return CHROME_PATH
    if IS_WINDOWS:
        candidates = [
            os.path.join(os.environ.get(env, ''), 'Google', 'Chrome', 'Application', 'chrome.exe')
            for env in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA')
            if os.environ.get(env)
        ]
    elif IS_MAC:
        candidates = ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome']
    else:
        candidates = [shutil.which(name) for name in ('google-chrome', 'google-chrome-stable', 'chromium')]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    raise SystemExit("Chrome 실행 파일을 찾지 못했습니다. 설정의 CHROME_PATH 에 경로를 직접 지정하세요.")

# 로그인 정보가 저장되는 Chrome 프로필 폴더 - 어디서 실행하든 스크립트 옆 폴더를 쓰도록 절대경로로
# 포트(=Chrome)마다 프로필 폴더가 달라야 한다. 같은 폴더를 Chrome 두 개가 동시에 쓸 수 없음
CHROME_PROFILE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), CHROME_PROFILE)

def keep_awake():
    """스크립트가 도는 동안 컴퓨터가 자동 잠자기에 들어가지 않게 한다.
    잠들었다 깨면 Chrome 과의 연결(DevTools)이 끊겨 예약 시각에 실패한다.
    (맥은 덮개를 닫으면 이것으로도 잠들 수 있으니 열어둘 것)"""
    try:
        if IS_MAC:
            # -i: 유휴 잠자기 방지, -w: 이 스크립트가 끝나면 caffeinate 도 같이 종료
            subprocess.Popen(['caffeinate', '-i', '-w', str(os.getpid())])
            print("잠자기 방지 켜짐 (caffeinate)")
        elif IS_WINDOWS:
            import ctypes
            ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            print("잠자기 방지 켜짐")
    except Exception as e:
        print(f"잠자기 방지 설정 실패({type(e).__name__}) - 전원 설정에서 잠자기를 꺼 두세요")

keep_awake()

def launch_chrome():
    """디버깅 포트가 닫혀 있으면 Chrome 을 띄우고 포트가 열릴 때까지 기다린다 (최대 15초)."""
    if is_port_open(CHROME_PORT):
        return
    subprocess.Popen([
        find_chrome(),
        f"--remote-debugging-port={CHROME_PORT}",
        f"--user-data-dir={CHROME_PROFILE_DIR}",
        "--no-first-run",
        "--no-default-browser-check"
    ])
    for _ in range(30):
        if is_port_open(CHROME_PORT):
            break
        time.sleep(0.5)

launch_chrome()

option = Options()
# 위에서 띄운 Chrome 에 붙기만 하므로 add_argument 로 넣는 실행 옵션(user-agent, window-size 등)은 적용되지 않는다.
# Chrome 실행 옵션이 필요하면 위 subprocess.Popen 인자에 넣을 것.
option.add_experimental_option("debuggerAddress", f"127.0.0.1:{CHROME_PORT}")

def port_owner(port):
    """포트를 점유한 프로세스 이름 (macOS/Linux 만, 실패 시 None)."""
    if IS_WINDOWS:
        return None
    try:
        out = subprocess.run(['lsof', '-nP', f'-iTCP:{port}', '-sTCP:LISTEN'],
                             capture_output=True, text=True, timeout=5).stdout.splitlines()
        return out[1].split()[0] if len(out) > 1 else None
    except Exception:
        return None

def connect_chrome(tries=5):
    """Chrome 디버깅 포트에 붙은 WebDriver 를 반환. 실패하면 (None, 마지막 예외)."""
    last_error = None
    for attempt in range(tries):
        try:
            return webdriver.Chrome(options=option), None
        except Exception as e:
            last_error = e
            print(f"Chrome 연결 재시도 ({attempt + 1}/{tries})...")
            time.sleep(2)
    return None, last_error

driver, last_error = connect_chrome()

if driver is None:
    owner = port_owner(CHROME_PORT)
    print(f"\nChrome 연결 실패: {type(last_error).__name__}: {str(last_error).splitlines()[0] if last_error else ''}")
    if owner:
        print(f"포트 {CHROME_PORT} 를 '{owner}' 프로세스가 사용 중입니다. Chrome 이 아니라면 다른 포트로 실행하세요:")
    else:
        print("다른 프로그램이 포트를 쓰고 있을 수 있습니다. 다른 포트로 실행해 보세요:")
    print(f"  python3 reservation.py --port {CHROME_PORT + 1} --profile {CHROME_PROFILE}")
    raise SystemExit(1)

try:
    driver.maximize_window()
except Exception:
    pass  # 이미 열린 창이면 maximize 실패할 수 있음

# ChromeDriver 경로 설정 (다운로드 폴더에 있는 chromedriver)
# service = Service()
 
# WebDriver에 Service 객체 전달
# driver = webdriver.Chrome(service=service)
 

class SlotTaken(Exception):
    """'예약이 마감되었습니다' 등 안내가 떠서 진행할 수 없음. slot 에 시도했던 (시작시, 끝시)."""
    slot = None

# 1순위: 네이버 예약 마감 안내 팝업 (div.confirm_alert_con[role=dialog] > .in_ly_dsc)
# 2순위: 그 외 팝업으로 보이는 요소 중 TAKEN_KEYWORDS 가 들어간 것
_FIND_NOTICE_JS = """
const keywords = arguments[0];
const visible = el => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
const ignores = arguments[1];
// confirm_alert_con 은 마감 안내뿐 아니라 '네이버페이로 이동합니다' 로딩 팝업에도 쓰이므로 문구로 구분한다
const isTaken = text => text && !ignores.some(k => text.includes(k)) && keywords.some(k => text.includes(k));
for (const el of document.querySelectorAll('.confirm_alert_con')) {
  if (!visible(el)) continue;
  const dsc = el.querySelector('.in_ly_dsc');
  const text = ((dsc || el).innerText || '').trim();
  if (isTaken(text)) return text;
}
const sel = '[role="dialog"],[role="alertdialog"],[role="alert"],'
  + '[class*="popup"],[class*="Popup"],[class*="layer"],[class*="Layer"],'
  + '[class*="modal"],[class*="Modal"],[class*="toast"],[class*="Toast"],'
  + '[class*="alert"],[class*="Alert"],[class*="dialog"],[class*="Dialog"]';
for (const el of document.querySelectorAll(sel)) {
  if (!visible(el)) continue;  // 안 보이는 요소 제외
  const text = (el.innerText || '').trim();
  if (text.length < 300 && isTaken(text)) return text;
}
return null;
"""

def is_taken_text(text):
    """마감 안내 문구인지. 정상 진행 안내(NOT_TAKEN_KEYWORDS)는 제외."""
    if not text:
        return False
    if any(k in text for k in NOT_TAKEN_KEYWORDS):
        return False
    return any(k in text for k in TAKEN_KEYWORDS)

def find_taken_notice():
    """브라우저 알림창(alert) 또는 화면 팝업에 '이미 예약됨' 류 안내가 있으면 그 문구를, 없으면 None.
    마감 문구가 아닌 알림창/팝업은 무시한다."""
    try:
        alert = driver.switch_to.alert
        text = alert.text
        if is_taken_text(text):
            alert.accept()
            return text
        return None  # 마감 안내가 아닌 알림창은 건드리지 않음
    except NoAlertPresentException:
        pass
    except UnexpectedAlertPresentException as e:
        return e.alert_text if is_taken_text(e.alert_text) else None
    try:
        return driver.execute_script(_FIND_NOTICE_JS, TAKEN_KEYWORDS, NOT_TAKEN_KEYWORDS)
    except UnexpectedAlertPresentException as e:
        return e.alert_text if is_taken_text(e.alert_text) else None
    except Exception:
        return None

def wait_or_taken(condition, timeout=10, interval=0.2):
    """condition(driver) 가 참이 될 때까지 기다리되, 중간에 '이미 예약됨' 안내가 뜨면 즉시 SlotTaken.
    시간 초과면 TimeoutError."""
    end = time.time() + timeout
    while time.time() < end:
        notice = find_taken_notice()
        if notice:
            raise SlotTaken(notice.replace('\n', ' ')[:100])
        try:
            value = condition(driver)
            if value:
                return value
        except UnexpectedAlertPresentException as e:
            if is_taken_text(e.alert_text):
                raise SlotTaken(e.alert_text[:100])
        except Exception:
            pass
        time.sleep(interval)
    raise TimeoutError(f"{timeout}초 내 화면 전환 없음")

def reservation_url(date, court):
    return f'{BIZ_URL}/{court}?startDate={date}'

TARGET_URL = reservation_url(DATES[0], COURTS[0])
# 기존 탭 정리: 첫 번째 탭만 남기고 나머지 닫기
handles = driver.window_handles
if len(handles) > 1:
    for handle in handles[1:]:
        driver.switch_to.window(handle)
        driver.close()
    driver.switch_to.window(handles[0])
else:
    driver.switch_to.window(handles[0])

def apply_stealth():
    driver.execute_cdp_cmd(
        "Page.addScriptToEvaluateOnNewDocument",
        {
            "source": """
            Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
            Object.defineProperty(navigator, 'languages', { get: () => ['ko-KR', 'ko', 'en-US', 'en'] });
            Object.defineProperty(navigator, 'platform', { get: () => '%s' });
            Object.defineProperty(navigator, 'plugins', { get: () => [1,2,3,4,5] });
            """ % ('Win32' if IS_WINDOWS else 'MacIntel')
        }
    )

def wait_page_loaded(timeout=10):
    WebDriverWait(driver, timeout).until(
        lambda d: d.execute_script("return document.readyState") == "complete"
    )

apply_stealth()

# URL 이동
driver.get(TARGET_URL)
wait_page_loaded()
print(f"현재 URL: {driver.current_url}")

def is_driver_alive():
    """Chrome 과의 연결이 살아 있는지 (잠자기 후 깨어나면 끊겨 있을 수 있음)."""
    try:
        driver.current_url
        return True
    except Exception:
        return False

def reconnect(open_url=None, new_tab=True):
    """끊긴 연결을 다시 맺는다. new_tab 이면 열려 있는 탭(결제 화면 등)은 건드리지 않고 새 탭을 열어 그 탭으로 전환,
    아니면 첫 번째 탭을 쓴다 (예약 시작 전).
    성공하면 True."""
    global driver
    print("Chrome 연결이 끊겨 다시 연결합니다...")
    try:
        driver.service.stop()  # 끊긴 chromedriver 만 종료 (Chrome 은 그대로)
    except Exception:
        pass
    launch_chrome()  # Chrome 자체가 꺼졌으면 다시 띄움
    new_driver, error = connect_chrome()
    if new_driver is None:
        print(f"Chrome 재연결 실패: {type(error).__name__}")
        return False
    driver = new_driver
    try:
        if new_tab:
            driver.switch_to.new_window('tab')
        else:
            driver.switch_to.window(driver.window_handles[0])
        apply_stealth()
        if open_url:
            driver.get(open_url)
            wait_page_loaded()
        print(f"Chrome 재연결 완료: {driver.current_url}")
        return True
    except Exception as e:
        print(f"Chrome 재연결 후 탭 준비 실패: {type(e).__name__}")
        return is_driver_alive()
 
# 서울 시간대 설정
seoul_tz = pytz.timezone('Asia/Seoul')
 
def is_time_button_available(xpath, wait=10):
    try:
        btn = WebDriverWait(driver, wait).until(
            EC.presence_of_element_located((By.XPATH, xpath))
        )
        li = btn.find_element(By.XPATH, "./ancestor::li")
        classes = li.get_attribute("class") or ""
        return "disabled" not in classes
    except Exception as e:
        print("ERROR:", e)
        return False

def click_button(xpath, wait=1):
    WebDriverWait(driver, wait).until(
        EC.element_to_be_clickable((By.XPATH, xpath))
    ).click()

def time_button_xpath(base_xpath, hour):
    """시간 버튼을 위치(li 순번)가 아닌 aria-label 로 찾는다. 예) 6시 → '오전 6:00', 14시 → '오후 2:00'
    목록이 몇 시부터 시작하든 상관없이 같은 시간 버튼을 찾을 수 있다."""
    ampm = '오전' if hour < 12 else '오후'
    h12 = hour % 12 or 12
    labels = {f'{ampm} {h12}:00', f'{ampm} {hour}:00'}  # 오후 표기가 2:00 / 14:00 중 어느 쪽이어도 대응
    cond = ' or '.join(f"@aria-label='{label}'" for label in sorted(labels))
    return f'{base_xpath}/li/button[{cond}]'

def slot_li_class(xpath):
    """시간 버튼을 감싼 li 의 class. 못 찾으면 ''."""
    try:
        return driver.find_element(By.XPATH, xpath).find_element(By.XPATH, "./ancestor::li").get_attribute("class") or ""
    except Exception:
        return ""

def is_slot_selected(xpath):
    # 선택되면 li 에 'HorizontalRangeSlotPicker__selected__xxxx' 가 붙는다 ('unselectable' 과 구분하려고 '__selected')
    return '__selected' in slot_li_class(xpath)

def wait_all_selected(xpaths, timeout=1.0):
    end = time.time() + timeout
    while True:
        if all(is_slot_selected(xp) for xp in xpaths):
            return True
        if time.time() >= end:
            return False
        time.sleep(0.1)

# 버튼 위에서 다른 요소(슬라이더 화살표 등)에 가려지지 않은 지점을 버튼 가운데 기준 (dx, dy) 로 반환. 없으면 null
_FIND_CLICK_POINT_JS = """
const b = arguments[0], r = b.getBoundingClientRect();
for (const fx of [0.5, 0.35, 0.65, 0.2, 0.8, 0.1, 0.9]) {
  const x = r.left + r.width * fx, y = r.top + r.height / 2;
  if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) continue;
  const hit = document.elementFromPoint(x, y);
  if (hit && (hit === b || b.contains(hit))) return [Math.round(x - (r.left + r.width / 2)), 0];
}
return null;
"""

def click_slot(xpath):
    """시간 버튼을 화면 가운데로 옮긴 뒤 클릭.
    시간 목록은 가로로 넘기는 슬라이더라, 화면 가장자리에 걸친 버튼(저녁 시간대 등)을 바로 클릭하면
    첫 클릭이 목록을 넘기는 데만 쓰이고 선택은 안 된다. 그러면 두 번째 시간만 1시간짜리로 선택된다."""
    btn = WebDriverWait(driver, 1).until(EC.presence_of_element_located((By.XPATH, xpath)))
    driver.execute_script("arguments[0].scrollIntoView({block:'center', inline:'center'});", btn)
    time.sleep(0.15)
    # 맨 끝 시간(오후 9시 등)은 가운데로 못 와서 '다음' 화살표 밑에 남는다 → 버튼에서 가려지지 않은 지점을 찾아 그곳을 클릭
    offset = driver.execute_script(_FIND_CLICK_POINT_JS, btn)
    if offset is None:
        click_button(xpath)  # 가려지지 않은 지점을 못 찾으면 기존 방식
    else:
        ActionChains(driver).move_to_element_with_offset(btn, offset[0], offset[1]).click().perform()

def select_slot_buttons(xpaths):
    """시작 시간부터 차례로 클릭 (범위 선택: 첫 클릭 = 시작, 다음 클릭 = 범위 확장).
    시작 시간이 선택되지 않았는데 다음 시간을 누르면 그 시간만 따로 선택되므로, 먼저 시작 선택을 확인한다."""
    for i, xp in enumerate(xpaths):
        click_slot(xp)
        if i == 0 and not wait_all_selected([xp], timeout=0.5):
            click_slot(xp)  # 첫 클릭이 씹혔으면 한 번 더
            wait_all_selected([xp], timeout=0.5)

def ensure_all_selected(xpaths, slot):
    """원하는 시간이 전부 선택됐는지 확인. 일부만 선택됐으면 처음부터 다시 한 번 선택해 보고,
    그래도 안 되면 SlotTaken 으로 이 시간대를 건너뛰게 한다 (1시간만 예약되는 것 방지)."""
    if wait_all_selected(xpaths):
        return
    missing = [xp for xp in xpaths if not is_slot_selected(xp)]
    if any('disabled' in slot_li_class(xp) for xp in missing):
        e = SlotTaken(f"{slot[0]}시~{slot[1]}시 중 일부 시간이 그새 마감되어 선택되지 않음")
        e.slot = slot
        raise e
    print(f"{slot[0]}시~{slot[1]}시 일부만 선택됨 - 처음부터 다시 선택")
    try:
        select_slot_buttons(xpaths)  # 시작 시간을 다시 누르면 새 선택으로 시작된다
    except Exception:
        pass
    if not wait_all_selected(xpaths):
        e = SlotTaken(f"{slot[0]}시~{slot[1]}시 전체 선택 실패 (일부만 선택됨)")
        e.slot = slot
        raise e

def do_reservation(skip_slots=()):
    """시간 선택 → 다음 → 동의하고 결제하기 클릭까지 수행. 성공 시 (시작시, 끝시, 결제화면 URL) 반환, 실패 시 False."""
    # 절대 경로(div[2]/div[3]) 대신 class 기반으로 탐색해 레이아웃 변동에 견고하게 대응
    # section_calendar > section_inner > section_content > time_area > slick-slider > time_list(ul) 안의 li
    base_xpath = (
        "//section[contains(@class,'section_calendar')]"
        "//div[contains(@class,'section_inner')]"
        "//div[contains(@class,'section_content')]"
        "//div[contains(@class,'time_area')]"
        "//div[contains(@class,'slick-slider')]"
        "//ul[contains(@class,'time_list')]"
    )

    # 우선순위 슬롯 + 나머지 시간대 순차 목록 생성 (중복 제거)
    all_slots = [
        (h, h + SLOT_HOURS) for h in range(RANGE_START, RANGE_END + 1)
        if not set(range(h, h + SLOT_HOURS)) & EXCLUDE_HOURS
    ]
    preferred_set = set(PREFERRED_SLOTS)
    remaining = [] if SLOTS_ONLY else [s for s in all_slots if s not in preferred_set]
    slots_to_try = [s for s in list(PREFERRED_SLOTS) + remaining if s not in skip_slots]

    selected_xpaths = None
    selected_slot = None
    for start_hour, end_hour in slots_to_try:
        hours = list(range(start_hour, end_hour))
        xpaths = [time_button_xpath(base_xpath, h) for h in hours]

        all_available = True
        for idx, xp in enumerate(xpaths):
            if not is_time_button_available(xp, wait=3 if idx == 0 else 1):
                all_available = False
                break

        if all_available:
            print(f"{start_hour}시~{end_hour}시 예약 가능! 선택합니다.")
            selected_xpaths = xpaths
            selected_slot = (start_hour, end_hour)
            break
        else:
            print(f"{start_hour}시~{end_hour}시 불가")

    if selected_xpaths:
        select_slot_buttons(selected_xpaths)
    else:
        print("희망 시간대 중 예약 가능한 슬롯이 없습니다.")
        return False

    # 클릭했다고 선택된 게 아니다: 첫 클릭이 슬라이더 이동에 쓰이거나, 그새 다른 사람이 가져가 disabled 가 되면
    # 클릭이 조용히 무시되고 1시간만 선택된 채로 '다음' 이 눌려 1시간만 예약된다.
    ensure_all_selected(selected_xpaths, selected_slot)
    print("시간 버튼 클릭 완료")
    time.sleep(random.uniform(0.3, 0.6))

    # [다음] 선택
    next_buttons = driver.find_elements(
        By.XPATH, '/html/body/div[1]/main/div[2]/div/button'
    )

    if not next_buttons:
        return False

    next_button = next_buttons[0]
    classes = next_button.get_attribute("class") or ""

    DISABLED_CLASS = 'NextButton__disabled__a3P-t'
    if DISABLED_CLASS in classes:
        return False
    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", next_button)
    next_button.click()
    print("다음 버튼 클릭 완료")

    # 예약 페이지로 넘어갔는지 확인 (페이지 URL 변경 체크) - '이미 예약됨' 안내가 뜨면 즉시 실패
    before_url = driver.current_url
    try:
        wait_or_taken(lambda d: d.current_url != before_url)
    except SlotTaken as e:
        e.slot = selected_slot
        raise
    print("동의하고 결제하기 화면으로 넘어갔습니다!")
    time.sleep(random.uniform(0.7, 1.2))

    if DRY_RUN:
        print("[DRY_RUN] 동의하고 결제하기 버튼은 누르지 않고 종료")
        return selected_slot + (driver.current_url,)

    # [동의하고 결제하기] 선택
    next_button = WebDriverWait(driver, 10).until(
        EC.element_to_be_clickable((By.XPATH, '/html/body/div[1]/div[2]/div[5]/div/button[2]'))
    )
    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", next_button)
    agree_url = driver.current_url
    handles_before = set(driver.window_handles)
    next_button.click()
    print("동의하고 결제하기 클릭 완료")

    try:
        payment_url = wait_payment_url(agree_url, handles_before)  # 마감 안내가 뜨면 SlotTaken
    except SlotTaken as e:
        e.slot = selected_slot
        raise
    if not payment_url:
        # 이미 누가 예약했거나 에러 팝업 등으로 결제 화면이 안 뜬 경우
        raise PaymentNotReached(selected_slot)
    print(f"결제 화면 URL: {payment_url}")
    return selected_slot + (payment_url,)

# 결제 화면이 열려 있는(또는 열렸을 수 있는) 탭/창. 다음 예약 시도에서 절대 재사용하지 않는다.
PROTECTED_HANDLES = set()

def protect_current_tab():
    try:
        PROTECTED_HANDLES.add(driver.current_window_handle)
    except Exception:
        pass

def current_tab_reusable():
    try:
        return driver.current_window_handle not in PROTECTED_HANDLES
    except Exception:
        return False

class PaymentNotReached(Exception):
    """동의하고 결제하기를 눌렀지만 결제 화면으로 넘어가지 못함."""
    def __init__(self, slot):
        super().__init__(f"{slot[0]}시~{slot[1]}시 결제 화면 진입 실패")

def wait_payment_url(agree_url, handles_before, wait=10):
    """동의하고 결제하기 클릭 후 결제 화면 URL 을 얻는다. 같은 탭 이동 / 새 창(팝업) 열림 둘 다 대응.
    '이미 예약됨' 안내가 뜨면 SlotTaken, 그 외 이유로 넘어가지 못하면(시간 초과 등) None 을 반환한다."""
    origin_handle = driver.current_window_handle
    try:
        wait_or_taken(
            lambda d: set(d.window_handles) - handles_before or d.current_url != agree_url,
            timeout=wait,
        )
        new_handles = set(driver.window_handles) - handles_before
        if new_handles:
            # 결제가 새 창으로 열린 경우: 새 창의 URL 을 읽고 원래 탭으로 복귀
            payment_handle = new_handles.pop()
            PROTECTED_HANDLES.add(payment_handle)
            driver.switch_to.window(payment_handle)
            WebDriverWait(driver, wait).until(lambda d: d.current_url not in ("", "about:blank"))
            url = driver.current_url
            driver.switch_to.window(origin_handle)
            return url
        PROTECTED_HANDLES.add(origin_handle)  # 같은 탭에서 결제 화면으로 이동한 경우
        return driver.current_url
    except SlotTaken:
        raise
    except Exception as e:
        print(f"결제 화면 진입 실패: {type(e).__name__}")
        try:
            driver.switch_to.window(origin_handle)
        except Exception:
            pass
        return None

def notify_success(date, court, slot):
    """do_reservation 성공 시에만 텔레그램 발송. 알림 실패가 다음 예약을 막지 않도록 예외를 밖으로 내보내지 않는다."""
    if not slot:
        return
    try:
        start_hour, end_hour, url = slot
        send_telegram(
            ("[테스트] " if DRY_RUN else "") +
            f"✅ [네이버 예약 성공] {date} 코트 {court} {start_hour}시~{end_hour}시 결제창 진입! 결제를 완료하세요.\n{url}"
        )
    except Exception as e:
        print(f"성공 알림 처리 실패: {type(e).__name__}")

def run_reservations():
    """DATES x COURTS 를 순서대로 시도. 날짜당 한 코트 성공하면 다음 날짜로 넘어간다.
    성공한 탭은 결제를 위해 그대로 두고, 실패한 탭은 다음 시도에 재사용한다."""
    results = []
    first_attempt = True
    reuse_current_tab = True  # 첫 시도는 이미 TARGET_URL 이 열린(새로고침된) 현재 탭 사용
    reconnects = 0  # 실행 중 Chrome 연결 끊김 재연결 횟수 (무한 반복 방지)

    for date in DATES:
        for court in COURTS:
            url = reservation_url(date, court)
            result = False
            keep_tab = False
            skip_slots = set()  # 마감 안내가 떴던 시간대 - 같은 코트 재시도 시 건너뜀

            # 마감 안내가 뜨면 그 시간대만 빼고 같은 코트의 남은 가능 시간대를 계속 시도.
            # 가능한 시간대가 더 없으면(do_reservation False) 다음 코트로. 시도할 때마다 시간대가 하나씩 빠지므로 무한 반복은 없다.
            attempt = 0
            while True:
                print(f"=== {date} 코트 {court} 예약 시도" + (f" (다른 시간 재시도 {attempt})" if attempt else "") + " ===")
                try:
                    if first_attempt:
                        first_attempt = False
                    else:
                        if not ((reuse_current_tab or attempt) and current_tab_reusable()):
                            # 새 탭은 Selenium 으로 직접 연다. 예전처럼 window.open 을 쓰면 팝업 차단으로 안 열리고,
                            # window_handles[-1] 이 결제 창일 수 있어 그 창에서 다음 예약을 진행해 결제 화면이 사라졌다.
                            driver.switch_to.new_window('tab')
                        driver.get(url)
                        wait_page_loaded()

                    result = do_reservation(skip_slots)
                except SlotTaken as e:
                    # 마감 안내 → 같은 탭을 새로고침해서 그 시간대만 빼고 다시 시도
                    if e.slot:
                        skip_slots.add(e.slot)
                    slot_text = f"{e.slot[0]}시~{e.slot[1]}시 " if e.slot else ""
                    print(f"{date} 코트 {court} {slot_text}마감: {e} - 다른 시간 재시도")
                    attempt += 1
                    if not e.slot:
                        break  # 어떤 시간대가 마감인지 모르면 같은 시도를 반복하게 되므로 다음 코트로
                    continue
                except PaymentNotReached as e:
                    # 혹시 실제로는 결제 화면이 떠 있을 수 있으니 이 탭은 닫거나 재사용하지 않고 남겨둔다
                    keep_tab = True
                    try:
                        PROTECTED_HANDLES.update(driver.window_handles)  # 결제 창이 늦게 떴을 수 있으니 지금 열린 탭은 모두 보호
                    except Exception:
                        protect_current_tab()
                    print(f"{date} 코트 {court} {e} - 다음 코트 시도")
                except Exception as e:
                    if not is_driver_alive() and reconnects < 3:
                        # 연결이 끊긴 것이면 다시 붙어서(새 탭) 같은 코트 재시도
                        reconnects += 1
                        if reconnect():
                            reuse_current_tab = True
                            continue
                    print(f"{date} 코트 {court} 예약 오류:", e)
                break  # 성공 / 가능한 시간 없음 / 마감 외 오류 → 이 코트는 종료

            print(f"=== {date} 코트 {court} 예약 {'완료' if result else '실패'} ===")
            # 성공한 탭은 결제용으로 남겨두고 다음 시도는 새 탭에서
            reuse_current_tab = not result and not keep_tab
            if result:
                notify_success(date, court, result)
                results.append((date, court))
                break

    print(f"=== 전체 예약 종료: 성공 {len(results)}/{len(DATES)} ===")
    for date, court in results:
        print(f"  - {date} 코트 {court}")

def near_run_time(now):
    """예약 시각 1분 전 ~ 예약 시각 분 사이인지."""
    run = now.replace(hour=RUN_HOUR, minute=RUN_MINUTE, second=0, microsecond=0)
    return 0 <= (run - now).total_seconds() <= 60 or (now.hour == RUN_HOUR and now.minute == RUN_MINUTE)

# 예약
keep_going = True
last_health_check = time.time()
while keep_going:
    # 현재 시간을 서울 시간으로 확인
    now = datetime.now(seoul_tz)
    print(now)

    # 예약 시도
    if now.hour == RUN_HOUR and now.minute == RUN_MINUTE and (now.second >= 0 and now.second <= 10):
        print("일찍 새로고침!")
        try:
            driver.refresh()
        except Exception as e:
            print(f"새로고침 실패({type(e).__name__})")
            if not is_driver_alive() and not reconnect(TARGET_URL, new_tab=False):
                print("Chrome 에 다시 연결하지 못해 예약을 진행할 수 없습니다.")
                raise SystemExit(1)
        time.sleep(random.uniform(0.6, 1))

        keep_going = False
        run_reservations()

    # 정해진 시간까지 대기
    if keep_going:
        print(f"현재 시간: {now.strftime('%H:%M:%S')} - 대기 중...")
        # 30초마다 Chrome 연결 확인 → 끊겼으면 예약 시각 전에 미리 다시 연결
        # (예약 시각 직전 1분은 확인을 건너뛰어 시작이 늦어지지 않게)
        if time.time() - last_health_check >= 30 and not near_run_time(now):
            last_health_check = time.time()
            if not is_driver_alive():
                reconnect(TARGET_URL, new_tab=False)
    time.sleep(random.choice([0.8, 1, 1.2]))
