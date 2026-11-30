
import streamlit as st
import cv2
import numpy as np
import qrcode
from io import BytesIO
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle, Circle
from datetime import datetime, timedelta, time

# 1. 기본 설정

st.set_page_config(
    page_title='Smart Classroom v2.5',
    page_icon='💡',
    layout='wide'
)

ROOMS = ['E6-502', 'E6-506', 'E6-314', 'E12-213']
STUDENTS = [f'STUDENT_{i:03d}' for i in range(1, 41)]

NIGHT_START = time(19, 0)
NIGHT_END = time(8, 0)
TRANSITION_START = time(18, 50)

OUTING_LIMIT = 15
ENTRY_PENALTY = 1
LIGHT_PENALTY = 3
WARNING_POINTS = 3
LIMIT_POINTS = 5
LONG_LIMIT_POINTS = 15
LIMIT_DAYS = 2
LONG_LIMIT_DAYS = 14

VOLTAGE = 220
POWER_FACTOR = 1.0
CURRENT_THRESHOLD = 0.1
QR_PREFIX = 'SMARTCLASS-DEMO:'

s = st.session_state

# 2. 시스템 초기화

def new_room():
    return {
        'people': set(),
        'qr': set(),
        'transition': set(),
        'outing': {},
        'last_exit': set(),
        'lights': [False] * 3,
        'watts': [200] * 3,
        'energy': 0.0,
        'waste': 0.0,
        'night_waste': 0.0
    }

def initialize():
    s.rooms = {name: new_room() for name in ROOMS}
    s.clock = datetime(2026, 11, 29, 18, 45)
    s.points = {p: 0 for p in STUDENTS}
    s.until = {p: None for p in STUDENTS}
    s.logs = []
    s.penalty_history = []
    s.schedules = []
    s.emergency = False
    s.message = ''
    s.level = 'info'

if 'rooms' not in s:
    initialize()

for name in ROOMS:
    if name not in s.rooms:
        s.rooms[name] = new_room()

    for key, value in new_room().items():
        if key not in s.rooms[name]:
            s.rooms[name][key] = value

if 'schedules' not in s:
    s.schedules = []

# 3. 메시지 및 기록

def msg(message, level='info'):
    s.message = message
    s.level = level

def log(room, person, action, result):
    s.logs.append({
        '시간': s.clock.strftime('%Y-%m-%d %H:%M'),
        '강의실': room,
        '학생': person,
        '구분': action,
        '결과': result
    })

# 4. 운영 시간

def night():
    now = s.clock.time()
    return now >= NIGHT_START or now < NIGHT_END

def scheduled_class(name):
    return any(
        item['room'] == name
        and item['start'] <= s.clock < item['end']
        for item in s.schedules
    )

def managed(name):
    return (
        night()
        and not scheduled_class(name)
        and not s.emergency
    )

def locked(name):
    return managed(name)

def transition_available(name):
    now = s.clock.time()

    normal_window = (
        TRANSITION_START <= now < NIGHT_START
        and not scheduled_class(name)
    )

    class_window = any(
        item['room'] == name
        and item['start'] <= s.clock < item['end']
        and item['end'] - timedelta(minutes=10) <= s.clock
        and (
            item['end'].time() >= NIGHT_START
            or item['end'].time() < NIGHT_END
        )
        for item in s.schedules
    )

    return (
        not s.emergency
        and (normal_window or class_window)
    )

# 5. 조명 및 가상 전류 감지

def power(r):
    return sum(
        w for w, on in zip(r['watts'], r['lights'])
        if on
    )

def measured_current(r):
    return power(r) / (VOLTAGE * POWER_FACTOR)

def light_detected(r):
    return measured_current(r) > CURRENT_THRESHOLD

def toggle(name, i):
    r = s.rooms[name]
    r['lights'][i] = not r['lights'][i]
    state = '점등' if r['lights'][i] else '소등'

    log(name, '-', f'조명 구역 {i + 1}', state)
    msg(f'{name} 조명 구역 {i + 1}: {state}', 'success')

# 6. 벌점 및 이용 제한

def restricted(p):
    return (
        s.until[p] is not None
        and s.clock < s.until[p]
    )

def status(p):
    if restricted(p):
        return '제한 종료: ' + s.until[p].strftime('%m/%d %H:%M')

    if s.points[p] >= WARNING_POINTS:
        return '이용 가능 (누적 경고)'

    return '이용 가능'

def penalty(person, amount, reason, room='관리자', source='시스템'):
    old = s.points[person]
    s.points[person] = max(0, old + amount)
    total = s.points[person]

    days = 0
    action = '벌점 기록'

    if amount > 0:
        if total >= LONG_LIMIT_POINTS:
            days = LONG_LIMIT_DAYS
        elif total >= LIMIT_POINTS:
            days = LIMIT_DAYS
        elif total >= WARNING_POINTS:
            action = '시스템 경고'

    if days > 0:
        end = s.clock + timedelta(days=days)
        s.until[person] = max(s.until[person] or end, end)
        action = f'{days}일 이용 제한'

    elif amount < 0 and total < LIMIT_POINTS:
        s.until[person] = None

    s.penalty_history.append({
        '시간': s.clock.strftime('%Y-%m-%d %H:%M'),
        '강의실': room,
        '학생': person,
        '사유': reason,
        '변경': total - old,
        '누적': total,
        '조치': action,
        '처리': source
    })

    log(
        room, person, '벌점 처리',
        f'{reason} / 누적 {total}점 / {action}'
    )

    return action

# 7. 이용 인원 확인

def active_users(name):
    r = s.rooms[name]
    return set(r['people']) | set(r['outing'].keys())

def registered_users(name):
    return set(s.rooms[name]['qr'])

def occupied_other_room(name, p):
    for other in ROOMS:
        if other == name:
            continue

        r = s.rooms[other]

        if p in r['people'] or p in r['outing']:
            return True

    return False

# 8. 야간 전환 등록

def register(name, p):
    r = s.rooms[name]

    if not transition_available(name):
        return msg('야간 전환 등록 시간이 아닙니다.', 'warning')

    if p not in r['people']:
        return msg('현재 재실 중인 학생만 등록 가능합니다.', 'warning')

    if restricted(p):
        return msg('야간 이용 제한 대상입니다.', 'error')

    if p in r['transition']:
        return msg('이미 전환 등록되었습니다.', 'warning')

    r['transition'].add(p)

    log(name, p, '야간 전환 등록', '등록 완료')
    msg('야간 전환 등록 완료', 'success')

def cancel_transition(name, p):
    r = s.rooms[name]

    if p not in r['transition']:
        return msg('전환 등록 기록이 없습니다.', 'warning')

    r['transition'].discard(p)

    log(name, p, '야간 전환 등록 취소', '취소 완료')
    msg('전환 등록 취소 완료', 'success')

# 9. 입실 및 외출 복귀

def enter(name, p, qr=False, test=False):
    r = s.rooms[name]

    if s.emergency:
        return msg('비상 상황: 신규 이용 대신 대피하세요.', 'warning')

    if p in r['people']:
        return msg('이미 현재 강의실에 재실 중입니다.', 'warning')

    if occupied_other_room(name, p):
        return msg('다른 강의실 이용 기록이 있습니다.', 'warning')

    if p in r['outing']:
        if not qr:
            return msg('외출 복귀 시 QR 인증이 필요합니다.', 'warning')

        if restricted(p):
            return msg('야간 이용 제한 기간 중입니다.', 'error')

        r['outing'].pop(p)
        r['people'].add(p)
        r['qr'].add(p)

        log(name, p, '외출 복귀', '정상 복귀')
        return msg('외출 복귀 완료', 'success')

    if test and not managed(name):
        return msg('야간 관리 시간 테스트 전용입니다.', 'warning')

    if managed(name) and not test:
        if not qr or restricted(p):
            reason = '야간 이용 제한 기간 중' if qr else 'QR 인증 필요'
            log(name, p, '입실 거부', reason)
            return msg(reason, 'error')

    r['people'].add(p)
    r['last_exit'].discard(p)

    if managed(name) and qr and not test:
        r['qr'].add(p)

    if test:
        result = '가상 QR 누락 테스트'
    elif managed(name):
        result = 'QR 인증 성공'
    else:
        result = '일반 입실'

    log(name, p, '입실', result)
    msg('입실 처리 완료', 'success')

# 10. 최종 퇴실

def leave(name, p, qr=False, automatic=False):
    r = s.rooms[name]

    was_present = p in r['people']
    was_outing = p in r['outing']
    had_entry = p in r['qr']

    if s.emergency or not managed(name):
        r['people'].discard(p)
        r['qr'].discard(p)
        r['transition'].discard(p)
        r['outing'].pop(p, None)

        result = '비상 대피: 벌점 면제' if s.emergency else '정상 퇴실'

        log(name, p, '퇴실', result)
        return msg(result, 'success')

    if not qr and not automatic:
        if not was_present:
            return msg('재실 기록이 없습니다.', 'warning')

        r['people'].discard(p)

        log(name, p, 'QR 미인증 퇴실', '관리자 확인 필요')
        return msg('퇴실 QR 누락: 관리자 확인 필요', 'warning')

    if (
        not was_present
        and not was_outing
        and not had_entry
        and p in r['last_exit']
    ):
        return msg('이미 처리된 퇴실 기록입니다.', 'warning')

    reasons = []
    total_penalty = 0

    if not had_entry:
        total_penalty += ENTRY_PENALTY
        reasons.append('입실 QR 기록 없음')

    r['people'].discard(p)
    r['qr'].discard(p)
    r['transition'].discard(p)
    r['outing'].pop(p, None)
    r['last_exit'].add(p)

    was_user = was_present or was_outing or had_entry

    if (
        was_user
        and not active_users(name)
        and not registered_users(name)
        and light_detected(r)
    ):
        total_penalty += LIGHT_PENALTY
        reasons.append('마지막 퇴실자 미소등')

    action = '외출 시간 초과 자동 퇴실' if automatic else '퇴실'
    current = measured_current(r)

    if total_penalty > 0:
        reason = ' / '.join(reasons)

        result = penalty(
            p, total_penalty, reason, name
        )

        log(
            name, p, action,
            f'{reason} / 벌점 {total_penalty}점 / 전류 {current:.2f} A'
        )

        msg(
            f'{reason} / 벌점 +{total_penalty}점 / {result}',
            'warning'
        )

    else:
        log(name, p, action, f'정상 퇴실 / 전류 {current:.2f} A')
        msg('정상 퇴실', 'success')

# 11. 외출 시스템

def start_outing(name, p):
    r = s.rooms[name]

    if not managed(name):
        return msg('야간 관리 시간에만 외출 등록이 필요합니다.', 'warning')

    if p in r['outing']:
        return msg('이미 외출 중입니다.', 'warning')

    if p not in r['qr']:
        if p in r['last_exit']:
            return msg('이미 처리된 인증입니다.', 'warning')

        penalty(p, ENTRY_PENALTY, '입실 기록 없는 외출 인증', name)
        r['last_exit'].add(p)

        return msg('입실 기록 없음: 벌점 1점 / 외출 등록 불가', 'error')

    if p not in r['people']:
        return msg('재실 중인 학생만 외출 등록 가능합니다.', 'warning')

    deadline = s.clock + timedelta(minutes=OUTING_LIMIT)

    r['outing'][p] = {
        'start': s.clock,
        'deadline': deadline
    }

    r['people'].discard(p)

    log(name, p, '외출', f'복귀 기한 {deadline:%H:%M}')

    msg(
        f'외출 등록 완료 / 복귀 기한 {deadline:%H:%M} / 미소등 허용',
        'success'
    )

def check_outing_timeout():
    if s.emergency:
        return

    for name in ROOMS:
        if not managed(name):
            continue

        r = s.rooms[name]

        expired = [
            p for p, data in r['outing'].items()
            if s.clock > data['deadline']
        ]

        for p in expired:
            leave(name, p, qr=True, automatic=True)

# 12. 운영 모드 전환

def clear_active_records(name):
    r = s.rooms[name]
    r['qr'].clear()
    r['transition'].clear()
    r['outing'].clear()
    r['last_exit'].clear()

def sync_modes(previous):
    for name in ROOMS:
        r = s.rooms[name]
        before = previous[name]
        after = managed(name)

        if not before and after:
            valid = r['transition'] & r['people']

            r['qr'] = {
                p for p in valid if not restricted(p)
            }

            r['transition'].clear()
            r['outing'].clear()
            r['last_exit'].clear()

            log(
                name, '시스템', '운영 전환',
                f"야간 QR 운영 / 전환 등록 {len(r['qr'])}명"
            )

        elif before and not after:
            clear_active_records(name)

            log(
                name, '시스템', '운영 전환',
                '출입 제한 해제 및 활성 QR 기록 초기화'
            )

# 13. 시간 진행 및 에너지 계산

def advance(minutes):
    for _ in range(minutes):
        previous = {name: managed(name) for name in ROOMS}

        for name in ROOMS:
            r = s.rooms[name]
            energy = power(r) / 60000

            r['energy'] += energy

            if not r['people']:
                r['waste'] += energy

                if managed(name) and not r['outing']:
                    r['night_waste'] += energy

        s.clock += timedelta(minutes=1)

        if s.clock.time() == NIGHT_END:
            for name in ROOMS:
                clear_active_records(name)

                log(
                    name, '시스템', '08시 자동 초기화',
                    '잠금 해제 및 QR 기록 삭제'
                )

        sync_modes(previous)
        check_outing_timeout()

        for p in STUDENTS:
            end = s.until[p]

            if end is not None and s.clock >= end:
                s.until[p] = None
                log('-', p, '이용 제한 종료', '재입실 가능')

def move():
    target = datetime.combine(s.clock.date(), s.target)

    if target < s.clock:
        target += timedelta(days=1)

    minutes = int((target - s.clock).total_seconds() / 60)
    advance(minutes)

# 14. 화재 및 재난 대응

def emergency(on):
    if on == s.emergency:
        return

    s.emergency = on

    for name in ROOMS:
        clear_active_records(name)

        log(
            name, '시스템', '비상 모드',
            '전체 잠금 해제' if on else '정상 운영 복귀'
        )

    if on:
        msg('비상 모드 활성화: 전체 출입문 잠금 해제', 'warning')
    else:
        msg('정상 운영 복귀: 야간 이용자는 QR 재등록 필요', 'success')

def evacuate():
    if not s.emergency:
        return

    for name in ROOMS:
        for p in list(s.rooms[name]['people']):
            leave(name, p, qr=False)

    msg('전체 가상 재실자 대피 완료', 'success')

def emergency_reregister(name, p):
    r = s.rooms[name]

    if not managed(name):
        return msg('야간 관리 시간에만 가능합니다.', 'warning')

    if p not in r['people']:
        return msg('재실 학생만 재등록 가능합니다.', 'warning')

    if restricted(p):
        return msg('야간 이용 제한 대상입니다.', 'error')

    r['qr'].add(p)
    r['last_exit'].discard(p)

    log(name, p, '관리자 재등록', '등록 완료')
    msg('관리자 재등록 완료', 'success')

# 15. 정규 강의 시간표

def add_schedule():
    start = datetime.combine(s.schedule_date, s.schedule_start)
    end = datetime.combine(s.schedule_date, s.schedule_end)

    if start == end:
        return msg('강의 시작 시간과 종료 시간이 같습니다.', 'warning')

    if end < start:
        end += timedelta(days=1)

    previous = {name: managed(name) for name in ROOMS}

    s.schedules.append({
        'room': s.schedule_room,
        'start': start,
        'end': end
    })

    sync_modes(previous)

    log(
        s.schedule_room, '시스템', '정규 강의 등록',
        f'{start:%m-%d %H:%M} ~ {end:%m-%d %H:%M}'
    )

    msg('정규 강의 시간표 등록 완료', 'success')

def clear_schedules():
    previous = {name: managed(name) for name in ROOMS}
    s.schedules.clear()
    sync_modes(previous)
    msg('정규 강의 시간표 초기화 완료', 'success')

# 16. 관리자 기능

def adjust():
    if not s.reason.strip():
        return msg('관리 사유를 입력하세요.', 'warning')

    penalty(
        s.admin_student,
        int(s.adjustment),
        s.reason,
        source='관리자'
    )

    msg('벌점 변경 완료', 'success')

def release():
    p = s.admin_student

    if not s.reason.strip():
        return msg('관리 사유를 입력하세요.', 'warning')

    s.until[p] = None

    log('관리자', p, '이용 제한 해제', s.reason)
    msg('이용 제한 해제 완료', 'success')

def reset():
    s.clear()
    initialize()

# 17. 강의실 평면도

def draw(name, r):
    fig, ax = plt.subplots(figsize=(10, 8))

    ax.set(
        xlim=(0, 12),
        ylim=(0, 10),
        aspect='equal'
    )

    ax.axis('off')

    ax.add_patch(
        Rectangle(
            (.5, .5), 10, 9,
            fc='#303846', ec='#777', lw=2
        )
    )

    ax.add_patch(
        Rectangle(
            (10.5, .5), 1.2, 9,
            fc='#D5D9DE', ec='#999'
        )
    )

    ax.add_patch(
        Rectangle(
            (2.5, 9), 6, .25,
            fc='#365E50'
        )
    )

    ax.text(
        5.5, 8.75, 'BLACKBOARD',
        ha='center', color='white'
    )

    ax.add_patch(
        Rectangle(
            (4.6, 8), 1.8, .5,
            fc='#9C8973'
        )
    )

    for i, on in enumerate(r['lights']):
        x = .8 + i * 3.15

        ax.add_patch(
            Rectangle(
                (x, 1), 3, 6.7,
                fc='#F4EBD8' if on else '#414B59',
                ec='#999', ls='--'
            )
        )

        ax.text(
            x + 1.5, 7.5,
            f'ZONE {i + 1}',
            ha='center',
            color='#333' if on else 'white'
        )

    seats = []

    for row in range(5):
        for col in range(4):
            x = 1 + col * 2.35
            y = 6.7 - row * 1.2

            ax.add_patch(
                Rectangle(
                    (x, y), 1.8, .45,
                    fc='#A99C89', ec='#777', lw=.5
                )
            )

            for j in range(2):
                cx = x + .2 + j * .9
                cy = y - .45

                ax.add_patch(
                    Rectangle(
                        (cx, cy), .5, .35,
                        fc='#8996A5'
                    )
                )

                seats.append((cx + .25, cy + .175))

    for i, on in enumerate(r['lights']):
        for row in range(5):
            x = 2.3 + i * 3.15
            y = 7 - row * 1.2

            ax.add_patch(
                Rectangle(
                    (x - .65, y - .08), 1.3, .16,
                    fc='#FFF5A5' if on else '#68717D',
                    ec='#999'
                )
            )

    for y in [5.8, 3]:
        ax.add_patch(
            Circle(
                (10, y), .17,
                fc='#68717D', ec='#999'
            )
        )

    for p in r['people']:
        x, y = seats[int(p[-3:]) - 1]

        if restricted(p):
            color = '#D9534F'
        elif p in r['qr']:
            color = '#428FD1'
        elif p in r['transition']:
            color = '#5C9E72'
        else:
            color = '#8996A5'

        ax.add_patch(
            Circle(
                (x, y), .19,
                fc=color, ec='white', zorder=10
            )
        )

        ax.text(
            x, y, p[-3:],
            ha='center', va='center',
            fontsize=5, color='white', zorder=11
        )

    door_locked = locked(name)
    color = '#D9534F' if door_locked else '#5C9E72'

    ax.plot(
        [10.5, 10.5], [.8, 2],
        color=color, lw=4
    )

    ax.text(
        11.1, .65,
        'LOCKED' if door_locked else 'UNLOCKED',
        ha='center', fontsize=7, color=color
    )

    for x, label, c in [
        (10.1, 'OUT', '#6389B8'),
        (10.65, 'IN', '#639C7C')
    ]:
        ax.add_patch(
            Rectangle(
                (x, 1.65), .25, .35, fc=c
            )
        )

        ax.text(
            x + .125, 2.15, label,
            ha='center', fontsize=8,
            color='white' if label == 'OUT' else '#333'
        )

    ax.set_title(name + ' - Floor Plan')
    fig.tight_layout()

    return fig

# 18. 데이터 출력 및 CSV 저장

def table_export(rows, label, key):
    df = pd.DataFrame(rows)

    if df.empty:
        st.caption('기록 없음')
        return

    st.dataframe(
        df,
        hide_index=True,
        width='stretch'
    )

    st.download_button(
        label,
        df.to_csv(index=False).encode('utf-8-sig'),
        key + '.csv',
        'text/csv',
        key=f'download_{key}'
    )

# 19. 실제 QR 이미지 생성 및 인식

def qr_bytes(person):
    buf = BytesIO()

    qrcode.make(QR_PREFIX + person).save(
        buf, format='PNG'
    )

    return buf.getvalue()

def decode_student(raw):
    img = cv2.imdecode(
        np.frombuffer(raw, dtype=np.uint8),
        cv2.IMREAD_COLOR
    )

    if img is None:
        return None, '이미지를 읽을 수 없습니다.'

    detector = cv2.QRCodeDetector()
    value, _, _ = detector.detectAndDecode(img)

    if not value:
        return None, 'QR을 인식하지 못했습니다. 다시 촬영하세요.'

    allowed = {
        QR_PREFIX + p: p for p in STUDENTS
    }

    if value not in allowed:
        return None, '등록되지 않은 QR 코드입니다.'

    return allowed[value], None

def scan_access():
    raw = (
        s.get('qr_photo')
        if s.qr_source == '카메라 촬영'
        else s.get('qr_upload')
    )

    if raw is None:
        return msg('먼저 QR 이미지를 촬영하거나 업로드하세요.', 'warning')

    try:
        person, error = decode_student(raw.getvalue())
    except (cv2.error, ValueError):
        return msg('QR 이미지 처리 오류: 다시 촬영하세요.', 'error')

    if error:
        return msg(error, 'error')

    name = s.qr_room
    action = s.qr_action

    if action == 'IN (입실 및 복귀)':
        enter(name, person, True)

    elif action == 'OUT (최종 퇴실)':
        leave(name, person, True)

    elif action == 'OUT (외출)':
        start_outing(name, person)

    elif action == '야간 전환 등록':
        register(name, person)

    elif action == '야간 전환 등록 취소':
        cancel_transition(name, person)

    s.message = f'{name} | {person} | {s.message}'

# 20. 메인 타이틀

st.title('강의실 출입관리 및 에너지 절감 시스템')

st.caption(
    'Smart Classroom v2.5 | '
    '카메라 QR 인식 및 가상 조명 상태 기반 프로토타입'
)

# 21. 사이드바

st.sidebar.header('가상 시간 제어')
st.sidebar.write(s.clock.strftime('%Y-%m-%d %H:%M'))

a, b = st.sidebar.columns(2)

for col, n, label in [
    (a, 1, '+1분'),
    (b, 10, '+10분'),
    (a, 15, '+15분'),
    (b, 30, '+30분'),
    (a, 60, '+1시간'),
    (b, 1440, '+1일'),
    (a, 2880, '+2일'),
    (b, 20160, '+14일')
]:
    col.button(
        label,
        on_click=advance,
        args=(n,),
        key=f't{n}',
        width='stretch'
    )

st.sidebar.time_input(
    '이동할 시간',
    value=time(19),
    key='target'
)

st.sidebar.button(
    '설정 시간으로 이동',
    on_click=move
)

st.sidebar.divider()

name = st.sidebar.selectbox('강의실', ROOMS)
r = s.rooms[name]

p = st.sidebar.selectbox(
    '개인 QR 식별번호',
    STUDENTS
)

st.sidebar.metric('선택 학생 벌점', s.points[p])
st.sidebar.write(status(p))

st.sidebar.button(
    '일반 입실',
    on_click=enter,
    args=(name, p),
    disabled=s.emergency
)

st.sidebar.button(
    '입실 QR 인증 / 외출 복귀',
    on_click=enter,
    args=(name, p, True),
    disabled=not managed(name)
)

st.sidebar.button(
    '기존 재실 학생 QR 등록',
    on_click=register,
    args=(name, p),
    disabled=not transition_available(name)
)

st.sidebar.button(
    '야간 전환 등록 취소',
    on_click=cancel_transition,
    args=(name, p),
    disabled=p not in r['transition']
)

st.sidebar.button(
    '외출 QR 인증 (15분)',
    on_click=start_outing,
    args=(name, p),
    disabled=not managed(name)
)

st.sidebar.button(
    '퇴실 QR 인식',
    on_click=leave,
    args=(name, p, True),
    disabled=not managed(name)
)

st.sidebar.button(
    'QR 없이 퇴실' if managed(name) else '일반 퇴실',
    on_click=leave,
    args=(name, p)
)

with st.sidebar.expander('가상 오류 테스트'):
    st.button(
        'QR 기록 없는 입실 생성',
        on_click=enter,
        args=(name, p, False, True),
        disabled=not managed(name)
    )

st.sidebar.divider()
st.sidebar.button('전체 초기화', on_click=reset)

# 22. 운영 상태 표시

if s.message:
    getattr(st, s.level)(s.message)

if s.emergency:
    st.error(
        '비상 모드: 전체 출입문 잠금 해제'
        ' · 대피 우선 · 벌점 면제'
    )

elif scheduled_class(name):
    st.info('정규 강의 운영: 출입 제한 예외 적용')

elif managed(name):
    st.info('야간 QR 인증 운영')

elif transition_available(name):
    st.info('주간 자유 출입 · 야간 전환 등록 가능')

else:
    st.info('주간 자유 출입')

main, qr_tab, records, admin, analysis = st.tabs([
    '강의실 운영',
    '실제 QR 인식',
    '출입 및 벌점 기록',
    '관리자 / 비상 대응',
    '에너지 분석'
])

# 23. 실제 QR 인식 탭

with qr_tab:
    st.subheader('가상 학생증 QR 발급 및 카메라 인증')

    st.caption(
        '실제 QR 이미지를 해독하는 시연입니다. '
        '크누피아 서버 인증은 연동하지 않았습니다.'
    )

    left, right = st.columns(2)

    with left:
        person = st.selectbox(
            'QR 발급 대상', STUDENTS,
            key='qr_issue'
        )

        png = qr_bytes(person)

        st.image(
            png, width=240,
            caption=person
        )

        st.download_button(
            '학생증 QR 이미지 저장',
            png,
            file_name=person + '.png',
            mime='image/png'
        )

    with right:
        st.selectbox(
            '인식기 설치 강의실',
            ROOMS,
            key='qr_room',
            index=ROOMS.index(name)
        )

        st.radio(
            '인식기 종류',
            [
                'IN (입실 및 복귀)',
                'OUT (최종 퇴실)',
                'OUT (외출)',
                '야간 전환 등록',
                '야간 전환 등록 취소'
            ],
            key='qr_action'
        )

        st.radio(
            'QR 입력 방식',
            ['카메라 촬영', '이미지 업로드'],
            key='qr_source',
            horizontal=True
        )

        if s.qr_source == '카메라 촬영':
            st.camera_input(
                '휴대폰의 QR을 촬영하세요',
                key='qr_photo'
            )

        else:
            st.file_uploader(
                'QR 이미지 선택',
                type=['png', 'jpg', 'jpeg'],
                key='qr_upload'
            )

        st.button(
            'QR 인식 및 출입 처리',
            on_click=scan_access,
            type='primary',
            width='stretch'
        )

        if s.message:
            getattr(st, s.level)(s.message)

        st.caption(
            '촬영 후 버튼을 한 번 누르면 출입을 처리합니다. '
            '재실 중복 및 벌점 검사는 기존 규칙을 따릅니다.'
        )

# 24. 강의실 운영 탭

with main:
    st.subheader(name + ' 실시간 운영 상태')

    if name != 'E6-502':
        st.warning('실측 전 임시 평면도 및 설비 용량입니다.')

    cols = st.columns(4)

    for c, (label, value) in zip(
        cols,
        [
            ('가상 시간', s.clock.strftime('%H:%M')),
            ('외부 출입문', '잠금' if locked(name) else '잠금 해제'),
            ('조명 소비전력', f'{power(r)} W'),
            ('가상 재실 인원', len(r['people']))
        ]
    ):
        c.metric(label, value)

    cols = st.columns(4)

    for c, (label, value) in zip(
        cols,
        [
            ('QR 등록 인원', len(r['qr'])),
            ('누적 소비량', f"{r['energy']:.3f} kWh"),
            ('공실 낭비량', f"{r['waste']:.3f} kWh"),
            ('점등 조명 수 (가정)', f"{sum(r['lights']) * 5}/17")
        ]
    ):
        c.metric(label, value)

    cols = st.columns(4)

    for c, (label, value) in zip(
        cols,
        [
            ('가상 측정 전류', f'{measured_current(r):.2f} A'),
            ('외출 인원', len(r['outing'])),
            ('야간 전환 등록', len(r['transition'])),
            ('전체 이용 인원', len(active_users(name)))
        ]
    ):
        c.metric(label, value)

    st.caption(
        '전류값은 실제 측정값이 아닌 '
        '가상 조명 상태 기반 계산값입니다.'
    )

    if not r['people'] and power(r):
        if r['outing']:
            st.info('외출 허용 시간 중: 조명 유지 허용')
        else:
            st.warning('가상 공실 미소등 상태')

    if managed(name) and any(
        restricted(x) for x in r['people']
    ):
        st.warning('야간 이용 제한 학생 재실 중: 관리자 확인 필요')

    cols = st.columns(4)

    for i in range(3):
        cols[i].button(
            f"ZONE {i + 1} : {'ON' if r['lights'][i] else 'OFF'}",
            on_click=toggle,
            args=(name, i),
            key=f'zone_{name}_{i}',
            type='primary' if r['lights'][i] else 'secondary',
            width='stretch'
        )

    cols[3].button(
        '원형 조명 OFF',
        disabled=True,
        width='stretch'
    )

    left, right = st.columns([2, 1])

    with left:
        fig = draw(name, r)
        st.pyplot(fig)
        plt.close(fig)

    with right:
        st.subheader('재실 학생')

        st.write(
            ', '.join(sorted(r['people'])) or '없음'
        )

        st.caption(
            '파랑: QR 등록 / 회색: 미등록 / '
            '빨강: 이용 제한 / 초록: 전환 등록'
        )

        for i in range(3):
            st.write(
                f"ZONE {i + 1}: "
                f"{r['watts'][i] if r['lights'][i] else 0} W"
            )

        st.subheader('외출 학생')

        outing_rows = []

        for person, data in r['outing'].items():
            remaining = max(
                0,
                int(
                    (data['deadline'] - s.clock).total_seconds() / 60
                )
            )

            outing_rows.append({
                '학생': person,
                '외출 시간': data['start'].strftime('%H:%M'),
                '복귀 기한': data['deadline'].strftime('%H:%M'),
                '남은 시간': f'{remaining}분'
            })

        if outing_rows:
            st.dataframe(
                outing_rows,
                hide_index=True,
                width='stretch'
            )
        else:
            st.write('없음')

        st.subheader('야간 전환 등록 학생')

        st.write(
            ', '.join(sorted(r['transition'])) or '없음'
        )

    st.subheader('전체 강의실 현황')

    st.dataframe(
        [
            {
                '강의실': n,
                '재실': len(x['people']),
                '외출': len(x['outing']),
                'QR 등록': len(x['qr']),
                '현재 소비 전력(W)': power(x),
                '전류(A)': round(measured_current(x), 2),
                '잠금': '잠금' if locked(n) else '해제'
            }
            for n, x in s.rooms.items()
        ],
        hide_index=True,
        width='stretch'
    )

# 25. 출입 및 벌점 기록 탭

with records:
    st.subheader('출입 기록')

    table_export(
        s.logs[::-1],
        '출입 기록 CSV',
        'access'
    )

    st.subheader('벌점 변경 및 위반 이력')

    table_export(
        s.penalty_history[::-1],
        '벌점 기록 CSV',
        'penalties'
    )

    st.subheader('학생별 통합 이용 자격')

    table_export(
        [
            {
                '학생': p,
                '벌점': s.points[p],
                '야간 자격': status(p)
            }
            for p in STUDENTS
        ],
        '학생별 벌점 CSV',
        'students'
    )

# 26. 관리자 / 비상 대응 탭

with admin:
    st.caption('가상 관리자 화면: 실제 관리자 인증 없음.')

    st.subheader('비상 대응')

    a, b, c = st.columns(3)

    a.button(
        '화재·재난 경보 발생',
        on_click=emergency,
        args=(True,),
        disabled=s.emergency,
        type='primary'
    )

    b.button(
        '전체 가상 재실자 대피',
        on_click=evacuate,
        disabled=not s.emergency
    )

    c.button(
        '경보 해제 및 정상 복귀',
        on_click=emergency,
        args=(False,),
        disabled=not s.emergency
    )

    st.caption(
        '실제 설비 연동 없음. '
        '대피 중 조명은 자동 제어하지 않음.'
    )

    st.button(
        '선택 학생 QR 재등록',
        on_click=emergency_reregister,
        args=(name, p),
        disabled=not managed(name)
    )

    st.divider()
    st.subheader('벌점 기준')

    st.table([
        {
            '위반 사항': '입실 기록 없는 퇴실',
            '벌점': '1점'
        },
        {
            '위반 사항': '마지막 퇴실자 미소등',
            '벌점': '3점'
        },
        {
            '위반 사항': '15분 이내 외출',
            '벌점': '없음'
        },
        {
            '위반 사항': '외출 시간 초과 후 최종 미소등',
            '벌점': '3점'
        }
    ])

    st.table([
        {
            '누적 벌점': '3~4점',
            '조치': '시스템 경고'
        },
        {
            '누적 벌점': '5~14점',
            '조치': '2일간 이용 제한'
        },
        {
            '누적 벌점': '15점 이상',
            '조치': '2주간 이용 제한'
        }
    ])

    st.subheader('벌점 변경 및 이용 제한 해제')

    st.selectbox(
        '관리 학생', STUDENTS,
        key='admin_student'
    )

    st.number_input(
        '벌점 변경량 (음수는 차감)',
        -100, 100, 1,
        key='adjustment'
    )

    st.text_input('관리 사유', key='reason')

    st.button('벌점 변경 적용', on_click=adjust)
    st.button('이용 제한 해제', on_click=release)

    st.divider()
    st.subheader('야간 정규 강의 시간표')

    st.selectbox(
        '강의실', ROOMS,
        key='schedule_room'
    )

    st.date_input(
        '강의 날짜',
        value=s.clock.date(),
        key='schedule_date'
    )

    a, b = st.columns(2)

    a.time_input(
        '강의 시작 시간',
        value=time(19),
        key='schedule_start'
    )

    b.time_input(
        '강의 종료 시간',
        value=time(21),
        key='schedule_end'
    )

    a.button('정규 강의 등록', on_click=add_schedule)
    b.button('강의 시간표 초기화', on_click=clear_schedules)

    table_export(
        [
            {
                '강의실': item['room'],
                '강의 시작': item['start'].strftime('%Y-%m-%d %H:%M'),
                '강의 종료': item['end'].strftime('%Y-%m-%d %H:%M')
            }
            for item in s.schedules
        ],
        '강의 시간표 CSV',
        'schedule'
    )

    st.divider()
    st.subheader('강의실별 조명 용량 설정')

    for n, x in s.rooms.items():
        with st.expander(n):
            for i in range(3):
                x['watts'][i] = st.number_input(
                    f'ZONE {i + 1} 용량 (W)',
                    0, 5000,
                    int(x['watts'][i]),
                    key=f'w_{n}_{i}'
                )

    st.caption(
        '용량 변경은 이후 시간 진행에만 반영됩니다. '
        '조명 수 및 배치는 임시 고정입니다.'
    )

# 27. 에너지 분석 탭

with analysis:
    st.subheader('가상 운영 에너지 집계')

    rows = [
        {
            '강의실': n,
            '총 소비량(kWh)': x['energy'],
            '공실 낭비량(kWh)': x['waste'],
            '야간 비허용 공실 낭비량(kWh)': x['night_waste']
        }
        for n, x in s.rooms.items()
    ]

    a, b, c = st.columns(3)

    a.metric(
        '전체 소비량',
        f"{sum(x['energy'] for x in s.rooms.values()):.3f} kWh"
    )

    b.metric(
        '전체 공실 낭비량',
        f"{sum(x['waste'] for x in s.rooms.values()):.3f} kWh"
    )

    c.metric(
        '야간 비허용 공실 낭비량',
        f"{sum(x['night_waste'] for x in s.rooms.values()):.3f} kWh"
    )

    table_export(rows, '에너지 집계 CSV', 'energy')

    st.bar_chart(
        pd.DataFrame(rows).set_index('강의실')
    )

    st.subheader('제도 도입 전후 예상 절감 효과')

    st.caption(
        '실측이 아닌 동일 이용 조건의 가정 기반 비교. '
        '야간 마지막 퇴실 후 미소등만 비교합니다.'
    )

    days = st.number_input(
        '운영 일수',
        1, 366, 120
    )

    events = st.number_input(
        '강의실별 하루 마지막 퇴실 횟수',
        0.0, 20.0, 1.0
    )

    hours = st.number_input(
        '미소등 발생 시 평균 지속 시간(h)',
        0.0, 13.0, 3.0
    )

    fraction = st.slider(
        '평균 점등 용량 비율(%)',
        0, 100, 100
    ) / 100

    before = st.slider(
        '도입 전 소등 준수율(%)',
        0, 100, 60
    ) / 100

    after = st.slider(
        '도입 후 소등 준수율(%)',
        0, 100, 90
    ) / 100

    price = st.number_input(
        '전력 단가(원/kWh)',
        min_value=0,
        value=130
    )

    comparison = []

    for n, x in s.rooms.items():
        base = (
            sum(x['watts']) / 1000
            * fraction
            * days
            * events
            * hours
        )

        e0 = base * (1 - before)
        e1 = base * (1 - after)

        comparison.append({
            '강의실': n,
            '도입 전 낭비(kWh)': e0,
            '도입 후 낭비(kWh)': e1,
            '예상 절감(kWh)': e0 - e1,
            '예상 절감액(원)': (e0 - e1) * price
        })

    e0 = sum(
        x['도입 전 낭비(kWh)']
        for x in comparison
    )

    e1 = sum(
        x['도입 후 낭비(kWh)']
        for x in comparison
    )

    a, b, c = st.columns(3)

    a.metric('도입 전 낭비', f'{e0:.2f} kWh')
    b.metric('도입 후 낭비', f'{e1:.2f} kWh')

    c.metric(
        '예상 절감',
        f'{e0 - e1:.2f} kWh',
        f'{(e0 - e1) / e0 * 100:.1f}%' if e0 else None
    )

    st.metric(
        '예상 연간 전기요금 절감액',
        f'{(e0 - e1) * price:,.0f}원'
    )

    table_export(
        comparison,
        '절감 효과 CSV',
        'comparison'
    )

    st.bar_chart(
        pd.DataFrame(comparison)
        .set_index('강의실')[
            [
                '도입 전 낭비(kWh)',
                '도입 후 낭비(kWh)'
            ]
        ]
    )

    if events * hours > 13:
        st.warning(
            '하루 미소등 시간 가정이 '
            '야간 운영 13시간을 초과합니다. '
            '중복 시간 가능성을 검토하세요.'
        )

    st.caption(
        '벌점 제도가 준수율을 얼마나 개선하는지는 '
        '별도 실증이 필요합니다.'
    )
