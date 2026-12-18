import calendar
import collections
import csv
import json
import re
import sqlite3
import ssl
import subprocess
import sys
import time as time_module
import unicodedata
import urllib.request
import urllib.error
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.contrib import messages
from .models import (
    normalize_subject_name, MonthlySetting, Course, ExamTask,
    PartTimeShift, CareerItem, FitnessLog, QuickTodo, AICommandLog,
    SchoolHoliday
)


# ==========================================
# 🎌 日本の国民の祝日（自動計算）＆ 休校日・長期休みエンジン
# ==========================================
def get_jp_public_holidays(year: int) -> dict:
    """指定年の日本の国民の祝日（振替休日・国民の休日を含む）を自動計算して {date: 祝日名} で返す"""
    holidays = {}

    def nth_monday(y, m, n):
        first = date(y, m, 1)
        offset = (0 - first.weekday()) % 7
        return first + timedelta(days=offset + 7 * (n - 1))

    holidays[date(year, 1, 1)] = "元日"
    holidays[nth_monday(year, 1, 2)] = "成人の日"
    holidays[date(year, 2, 11)] = "建国記念の日"
    holidays[date(year, 2, 23)] = "天皇誕生日"

    vernal_day = int(20.8431 + 0.242194 * (year - 1980)) - int(
        (year - 1980) / 4
    )
    holidays[date(year, 3, vernal_day)] = "春分の日"

    holidays[date(year, 4, 29)] = "昭和の日"
    holidays[date(year, 5, 3)] = "憲法記念日"
    holidays[date(year, 5, 4)] = "みどりの日"
    holidays[date(year, 5, 5)] = "こどもの日"
    holidays[nth_monday(year, 7, 3)] = "海の日"
    holidays[date(year, 8, 11)] = "山の日"
    holidays[nth_monday(year, 9, 3)] = "敬老の日"

    autumn_day = int(23.2488 + 0.242194 * (year - 1980)) - int(
        (year - 1980) / 4
    )
    holidays[date(year, 9, autumn_day)] = "秋分の日"

    holidays[nth_monday(year, 10, 2)] = "スポーツの日"
    holidays[date(year, 11, 3)] = "文化の日"
    holidays[date(year, 11, 23)] = "勤労感謝の日"

    sorted_dates = sorted(holidays.keys())
    for i in range(len(sorted_dates) - 1):
        if (sorted_dates[i + 1] - sorted_dates[i]).days == 2:
            between = sorted_dates[i] + timedelta(days=1)
            if between.weekday() != 6 and between not in holidays:
                holidays[between] = "国民の休日"

    for d in sorted(list(holidays.keys())):
        if d.weekday() == 6:
            sub = d + timedelta(days=1)
            while sub in holidays:
                sub += timedelta(days=1)
            holidays[sub] = f"振替休日（{holidays[d]}）"

    return holidays


def get_holiday_name_for_date(target_date: date) -> str:
    """指定日が①日本の祝日 または ②手動登録の休校日・長期休み ならその名称を返す（平日なら空文字）"""
    custom_h = SchoolHoliday.objects.filter(
        start_date__lte=target_date, end_date__gte=target_date
    ).first()
    jp_holidays = get_jp_public_holidays(target_date.year)
    jp_name = jp_holidays.get(target_date, "")

    if custom_h and jp_name:
        return f"{jp_name} / {custom_h.title}"
    if jp_name:
        return jp_name
    if custom_h:
        return custom_h.title
    return ""


def build_holiday_date_map(center_year: int) -> dict:
    """前年・当年・翌年の『日本の祝日』＋『登録済みの休校日・長期休み』を {'YYYY-MM-DD': '名称'} で返す"""
    h_map = {}
    for y in (center_year - 1, center_year, center_year + 1):
        for dt, name in get_jp_public_holidays(y).items():
            h_map[dt.strftime("%Y-%m-%d")] = f"🎌 {name}"

    for h in SchoolHoliday.objects.all():
        cur = h.start_date
        icon = (
            "🌻"
            if h.holiday_type == "summer"
            else (
                "⛄"
                if h.holiday_type == "winter"
                else ("🌸" if h.holiday_type == "spring" else "🏖️")
            )
        )
        while cur <= h.end_date:
            k = cur.strftime("%Y-%m-%d")
            if k in h_map:
                h_map[k] = f"{h_map[k]}・{h.title}"
            else:
                h_map[k] = f"{icon} {h.title}"
            cur += timedelta(days=1)
    return h_map


# ==========================================
# 🔢 授業の丸数字（①〜㉚）・12色ユニーク色パレット ＆ 基本定数
# ==========================================
CIRCLED_NUMS = [
    "①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧", "⑨", "⑩",
    "⑪", "⑫", "⑬", "⑭", "⑮", "⑯", "⑰", "⑱", "⑲", "⑳",
    "㉑", "㉒", "㉓", "㉔", "㉕", "㉖", "㉗", "㉘", "㉙", "㉚",
]

SUBJECT_COLOR_PALETTE = [
    '#dbeafe',  # ブルー
    '#d1fae5',  # グリーン
    '#fef3c7',  # イエロー
    '#fce7f3',  # ピンク
    '#ede9fe',  # パープル
    '#ffedd5',  # オレンジ
    '#cffafe',  # シアン（水色）
    '#ecfccb',  # ライム（黄緑）
    '#e0e7ff',  # インディゴ（藍）
    '#ffe4e6',  # ローズ（赤系）
    '#ccfbf1',  # ティール（青緑）
    '#f3e8ff',  # ラベンダー
]

NO_NUMBER_SUBJECTS = (
    "課題作成", "自主学習", "SPI", "ＳＰＩ", "ES", "ＥＳ", "答案作成",
    "オリエンテーション", "ガイダンス", "ホームルーム",
)

NO_EXAM_KEYWORDS = (
    "SPI", "ＳＰＩ", "就職対策", "ES", "ＥＳ", "答案作成", "筆記試験",
    "課題作成", "自主学習", "オリエンテーション", "ガイダンス", "ホームルーム",
)


NO_EXAM_PATTERN = re.compile(
    r"(?:^|[\s ・/（(])(SPI|ＳＰＩ|ES|ＥＳ|就職対策|答案作成|筆記試験|課題作成|自主学習|オリエンテーション|ガイダンス|ホームルーム)(?:$|[\s ・/）)対策演習])"
)

def _strip_course_number(name_str: str) -> str:
    """科目名末尾の回数表記（①〜㉚・数字・第○回・ローマ数字）を除去する（SPI/AIは壊さない）"""
    s = str(name_str or "").strip()
    s = re.sub(
        r"[\s ]*(?:第?\d+[回講]?|[①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳㉑㉒㉓㉔㉕㉖㉗㉘㉙㉚]+|[０-９]+|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+|(?<![A-Za-z])(?:I{1,3}|IV|VI{1,3}|IX|X))\s*$",
        "",
        s,
    )
    return s.strip() or str(name_str or "").strip()


def parse_bool(val, default=False):
    """LLMの文字列 'false' が True 扱いされるバグを防ぐ安全な真偽値変換"""
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ('true', '1', 'yes', 'on'):
            return True
        if low in ('false', '0', 'no', 'off', ''):
            return False
    return default


def safe_csv_cell(val) -> str:
    """Excelの数式インジェクション対策"""
    s = str(val if val is not None else '')
    if s and s[0] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + s
    return s


def has_unpassed_reports(subject_title: str) -> bool:
    """指定科目に未合格のレポート課題が残っているかを判定する"""
    u_name = _strip_course_number(normalize_subject_name(subject_title))
    if not u_name:
        return False
    return any(
        is_same_subject_group(a.unified_subject_name, u_name) and not a.is_completed
        for a in ExamTask.objects.filter(category='assignment')
    )


def _extract_session_num(name_str: str):
    """科目名末尾に ①〜㉚ または数字があればその数値を返す"""
    s = str(name_str or "").strip()
    for idx, c_num in enumerate(CIRCLED_NUMS, start=1):
        if s.endswith(c_num):
            return idx
    norm_s = unicodedata.normalize("NFKC", s)
    m = re.search(r"(\d+)$", norm_s)
    if m:
        return int(m.group(1))
    return None


def _to_circled_name(base_name: str, seq_num: int) -> str:
    if 1 <= seq_num <= len(CIRCLED_NUMS):
        return f"{base_name}{CIRCLED_NUMS[seq_num - 1]}"
    return f"{base_name}{seq_num}"


def pick_unique_subject_color(base_subj_name: str, requested_color: str, fallback_name: str = "") -> str:
    """既存科目ならその色を維持し、新規科目で 'auto' の場合は他科目と被らないユニーク色を自動選択する"""
    if requested_color and requested_color != 'auto':
        return requested_color

    u_name = _strip_course_number(normalize_subject_name(base_subj_name))
    u_fallback = _strip_course_number(normalize_subject_name(fallback_name)) if fallback_name else ""

    existing = next(
        (
            c for c in Course.objects.all()
            if c.color and (
                is_same_subject_group(c.unified_name, u_name)
                or (u_fallback and is_same_subject_group(c.unified_name, u_fallback))
            )
        ),
        None,
    )
    if existing and existing.color:
        return existing.color

    used_colors = [c.color for c in Course.objects.all() if c.color]
    for candidate in SUBJECT_COLOR_PALETTE:
        if candidate not in used_colors:
            return candidate
    return min(SUBJECT_COLOR_PALETTE, key=lambda col: used_colors.count(col))


PERIOD_TIMES = {
    1: "09:30 - 11:00",
    2: "11:10 - 12:40",
    3: "13:40 - 15:10",
}

PERIOD_START_END = {
    1: (time(9, 30), time(11, 0)),
    2: (time(11, 10), time(12, 40)),
    3: (time(13, 40), time(15, 10)),
}

WEEKDAY_JP = ['月', '火', '水', '木', '金', '土', '日']

BILL_PREFIX = "[BILL_V1]"

BILL_CATEGORY_LABELS = {
    'food': '食費・スーパー',
    'utility': '光熱費・通信・家賃',
    'installment': '分割払・クレカ請求',
    'sub': 'ジム・サブスク・自己投資',
    'transit': '交通費・Suica/PASMO',
    'other': '日用品・その他',
}

BILL_METHOD_LABELS = {
    'cash_ic': 'Suica / PASMO / 電子マネー',
    'card': 'クレジットカード / デビット',
    'installment': '0%分割 / あと払い (Paidy等)',
    'bank': '口座振替 / 銀行振込 / 現金',
}


def is_ajax_request(request):
    return (
        request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        or 'application/json' in request.headers.get('Accept', '')
    )


def safe_int(val, default=0):
    try:
        return int(val)
    except (ValueError, TypeError):
        return default


def parse_date_safe(date_str, fallback=None):
    if not date_str:
        return fallback
    try:
        return datetime.strptime(str(date_str).strip()[:10], '%Y-%m-%d').date()
    except Exception:
        return fallback


def parse_time_safe(time_str, fallback=None):
    if not time_str:
        return fallback
    try:
        return datetime.strptime(str(time_str).strip()[:5], '%H:%M').time()
    except Exception:
        return fallback


def parse_year_month(ym_str):
    today = date.today()
    if ym_str:
        try:
            parts = str(ym_str).strip().split('-')
            y, m = int(parts[0]), int(parts[1])
            if 1 <= m <= 12:
                return y, m
        except Exception:
            pass
    return today.year, today.month


def get_prev_next_month(year, month):
    prev_y, prev_m = (year - 1, 12) if month == 1 else (year, month - 1)
    next_y, next_m = (year + 1, 1) if month == 12 else (year, month + 1)
    return f"{prev_y:04d}-{prev_m:02d}", f"{next_y:04d}-{next_m:02d}"


def get_pay_period_dates(year, month, cycle_type):
    prev_y, prev_m = (year - 1, 12) if month == 1 else (year, month - 1)
    next_y, next_m = (year + 1, 1) if month == 12 else (year, month + 1)

    if cycle_type == 'prev21_cur20':
        return date(prev_y, prev_m, 21), date(year, month, 20)
    else:
        return date(year, month, 21), date(next_y, next_m, 20)


def redirect_with_state(month_str, tab_str='overview', cmd_open=False):
    url = reverse('dashboard')
    params = {}
    if month_str:
        params['month'] = month_str
    if tab_str:
        params['tab'] = tab_str
    if cmd_open:
        params['ai'] = '1'
    if params:
        return redirect(f"{url}?{urlencode(params)}")
    return redirect('dashboard')


def get_or_init_monthly_setting(selected_ym, prev_ym, create_if_missing=False):
    """GET閲覧時はDBに空レコードを作らずメモリ上のデフォルト設定を返し、POST時のみ保存する"""
    setting = MonthlySetting.objects.filter(target_month=selected_ym).first()
    if not setting:
        prev_setting = MonthlySetting.objects.filter(target_month=prev_ym).first()
        latest_setting = MonthlySetting.objects.order_by('-target_month').first()
        base = prev_setting or latest_setting
        base_cycle = base.pay_cycle if (base and base.pay_cycle in ('cur21_next20', 'prev21_cur20')) else 'cur21_next20'
        kwargs = dict(
            target_month=selected_ym,
            fixed_transport_fee=base.fixed_transport_fee if base else 0,
            default_hourly_wage=base.default_hourly_wage if base else 1626,
            pay_cycle=base_cycle,
            gemini_api_key=base.gemini_api_key if base else "",
        )
        setting = MonthlySetting.objects.create(**kwargs) if create_if_missing else MonthlySetting(**kwargs)
    else:
        if setting.pay_cycle not in ('cur21_next20', 'prev21_cur20'):
            setting.pay_cycle = 'cur21_next20'
            if create_if_missing:
                setting.save()
        if not setting.gemini_api_key:
            with_key = MonthlySetting.objects.exclude(gemini_api_key="").first()
            if with_key:
                setting.gemini_api_key = with_key.gemini_api_key
                if create_if_missing:
                    setting.save()
    return setting


def is_same_subject_group(name_a, name_b):
    ua = _strip_course_number(normalize_subject_name(name_a))
    ub = _strip_course_number(normalize_subject_name(name_b))
    return bool(ua and ub and ua == ub)


def auto_clean_and_merge_duplicates():
    cleaned_count = 0

    seen_slots = {}
    for c in Course.objects.filter(period__in=[1, 2, 3]).order_by('-id'):
        slot_key = (c.class_date, c.period)
        if slot_key in seen_slots:
            c.delete()
            cleaned_count += 1
        else:
            seen_slots[slot_key] = c.id

    all_courses = list(Course.objects.all().order_by('-id'))
    unified_groups = {}
    for c in all_courses:
        u_name = _strip_course_number(c.unified_name)
        if not u_name:
            continue
        matched_key = next((k for k in unified_groups.keys() if is_same_subject_group(k, u_name)), u_name)
        unified_groups.setdefault(matched_key, []).append(c)

    for u_name, c_list in unified_groups.items():
        primary = c_list[0]
        teacher_val = next((x.teacher for x in c_list if x.teacher), "")
        color_val = primary.color or '#dbeafe'
        has_exam_val = primary.has_unit_exam
        credits_val = primary.credits if has_exam_val else 0

        real_slots = [x for x in c_list if x.period in (1, 2, 3)]
        master_only_slots = [x for x in c_list if x.period == 0]

        if real_slots and master_only_slots:
            for m_slot in master_only_slots:
                m_slot.delete()
                cleaned_count += 1
        elif len(master_only_slots) > 1:
            for m_slot in master_only_slots[1:]:
                m_slot.delete()
                cleaned_count += 1

        for x in Course.objects.all():
            if is_same_subject_group(x.unified_name, u_name):
                changed = False
                if x.has_unit_exam != has_exam_val:
                    x.has_unit_exam = has_exam_val
                    changed = True
                if x.credits != credits_val:
                    x.credits = credits_val
                    changed = True
                if teacher_val and x.teacher != teacher_val:
                    x.teacher = teacher_val
                    changed = True
                if x.color != color_val:
                    x.color = color_val
                    changed = True
                if changed:
                    x.save()

    seen_unit_exams = {}
    for ue in ExamTask.objects.filter(category='unit_exam').order_by('-is_completed', '-id'):
        u_name = _strip_course_number(ue.unified_subject_name)
        if not u_name:
            continue
        matched_ue_key = next((k for k in seen_unit_exams.keys() if is_same_subject_group(k, u_name)), None)
        if matched_ue_key:
            ue.delete()
            cleaned_count += 1
        else:
            seen_unit_exams[u_name] = ue

    return cleaned_count


def sync_unified_subject_settings(raw_or_unified_name, has_unit_exam, credits, new_base_name=None, teacher=None, color=None):
    target_unified = _strip_course_number(normalize_subject_name(raw_or_unified_name))
    if not target_unified:
        return

    clean_new_base = _strip_course_number(normalize_subject_name(new_base_name)) if new_base_name else target_unified
    final_credits = credits if has_unit_exam else 0

    for c in Course.objects.all():
        if is_same_subject_group(c.unified_name, target_unified) or is_same_subject_group(c.unified_name, clean_new_base):
            if new_base_name and _strip_course_number(c.unified_name) != clean_new_base:
                seq_num = _extract_session_num(c.name)
                if seq_num is not None and c.period in (1, 2, 3):
                    c.name = _to_circled_name(clean_new_base, seq_num)
                else:
                    c.name = clean_new_base
            c.has_unit_exam = has_unit_exam
            c.credits = final_credits
            if teacher is not None:
                c.teacher = teacher
            if color is not None:
                c.color = color
            c.save()

    for e in ExamTask.objects.filter(category='unit_exam'):
        if is_same_subject_group(e.unified_subject_name, target_unified) or is_same_subject_group(e.unified_subject_name, clean_new_base):
            if new_base_name:
                e.title = f"{clean_new_base} 単位修得試験"
            e.credits = final_credits
            e.save()


def build_unified_day_list(start_d, end_d, scheduled_courses, all_exams, all_shifts, all_fitness, today, holiday_date_map=None):
    if holiday_date_map is None:
        holiday_date_map = {}
    courses_by_d = collections.defaultdict(list)
    exams_by_d = collections.defaultdict(list)
    shifts_by_d = collections.defaultdict(list)
    fit_by_d = collections.defaultdict(list)
    for c in scheduled_courses:
        courses_by_d[c.class_date].append(c)
    for e in all_exams:
        exams_by_d[e.target_date].append(e)
    for s in all_shifts:
        shifts_by_d[s.shift_date].append(s)
    for f in all_fitness:
        fit_by_d[f.log_date].append(f)

    days_list = []
    cur_d = start_d
    while cur_d <= end_d:
        d_str = cur_d.strftime('%Y-%m-%d')
        d_courses = courses_by_d[cur_d]
        d_exams = exams_by_d[cur_d]
        d_shifts = shifts_by_d[cur_d]
        d_fit = fit_by_d[cur_d]
        h_title = holiday_date_map.get(d_str, '')
        days_list.append({
            'date': cur_d,
            'date_str': d_str,
            'month_num': cur_d.month,
            'day_num': cur_d.day,
            'weekday_num': cur_d.weekday(),
            'weekday_jp': WEEKDAY_JP[cur_d.weekday()],
            'is_today': (cur_d == today),
            'is_saturday': (cur_d.weekday() == 5),
            'is_sunday': (cur_d.weekday() == 6),
            'courses': d_courses,
            'exams': d_exams,
            'shifts': d_shifts,
            'fitness': d_fit,
            'holiday_title': h_title,
            'occupied_periods': [c.period for c in d_courses],
            'has_any': bool(d_courses or d_exams or d_shifts or d_fit or h_title),
        })
        cur_d += timedelta(days=1)
    return days_list


def build_activity_heatmap(today, scheduled_courses, all_exams, all_shifts, all_fitness):
    end_d = today + timedelta(days=(6 - today.weekday()))
    start_d = end_d - timedelta(days=83)

    practice_logs = list(AICommandLog.objects.filter(
        user_command__startswith='[Practice:'
    ))

    att_by_d = collections.Counter(c.class_date for c in scheduled_courses if c.status == 'attended')
    sched_by_d = collections.Counter(c.class_date for c in scheduled_courses if c.status == 'scheduled')
    shift_by_d = collections.Counter(s.shift_date for s in all_shifts)
    exam_by_d = collections.Counter(e.target_date for e in all_exams)
    fit_by_d = collections.Counter(f.log_date for f in all_fitness)
    prac_by_d = collections.Counter(
        timezone.localtime(pl.created_at).date() if timezone.is_aware(pl.created_at) else pl.created_at.date()
        for pl in practice_logs
    )

    weeks = []
    cur_d = start_d
    total_active_days = 0

    for _ in range(12):
        week_days = []
        for _ in range(7):
            c_cnt = att_by_d[cur_d]
            c_sched = sched_by_d[cur_d]
            s_cnt = shift_by_d[cur_d]
            e_cnt = exam_by_d[cur_d]
            f_cnt = fit_by_d[cur_d]
            p_cnt = prac_by_d[cur_d]

            score = (c_cnt * 2) + c_sched + (s_cnt * 2) + (e_cnt * 2) + (f_cnt * 2) + (p_cnt * 2)
            if score == 0:
                level = 0
            elif score <= 2:
                level = 1
            elif score <= 4:
                level = 2
            elif score <= 6:
                level = 3
            else:
                level = 4

            if score > 0:
                total_active_days += 1

            parts = []
            if c_cnt or c_sched:
                parts.append(f"授業:{c_cnt + c_sched}コマ")
            if s_cnt:
                parts.append(f"バイト:{s_cnt}件")
            if e_cnt:
                parts.append(f"試験/課題:{e_cnt}件")
            if f_cnt:
                parts.append(f"筋トレ:{f_cnt}回")
            if p_cnt:
                parts.append(f"タイピング/コード演習:{p_cnt}回")

            tooltip = f"{cur_d.month}/{cur_d.day}({WEEKDAY_JP[cur_d.weekday()]}): " + ("・".join(parts) if parts else "記録なし")

            week_days.append({
                'date_str': cur_d.strftime('%Y-%m-%d'),
                'level': level,
                'is_today': (cur_d == today),
                'tooltip': tooltip,
            })
            cur_d += timedelta(days=1)
        weeks.append(week_days)

    return weeks, total_active_days


# ==========================================
# 💸 支出・請求（Bills）＆ レシート画像管理エンジン
# ==========================================
def get_monthly_bills_data(sel_year, sel_month, monthly_total_pay_raw):
    ym_prefix = f"{sel_year:04d}-{sel_month:02d}"
    logs = AICommandLog.objects.filter(user_command__startswith=BILL_PREFIX).order_by('-id')

    all_bills = []
    month_bills = []
    paid_total = 0
    unpaid_total = 0
    unpaid_count = 0
    cat_totals = {k: 0 for k in BILL_CATEGORY_LABELS.keys()}

    for log in logs:
        try:
            payload = json.loads(log.ai_action_summary)
        except Exception:
            continue

        b_date_str = str(payload.get('bill_date') or '')[:10]
        b_date = parse_date_safe(b_date_str, date.today())
        amount = safe_int(payload.get('amount'), 0)
        cat_code = payload.get('category', 'food')
        method_code = payload.get('payment_method', 'cash_ic')
        status = payload.get('status', 'paid')
        receipt_data = payload.get('receipt_image', '')

        item = {
            'pk': log.pk,
            'title': payload.get('title', '支出項目'),
            'amount': amount,
            'amount_fmt': f"{amount:,}",
            'category': cat_code,
            'category_label': BILL_CATEGORY_LABELS.get(cat_code, 'その他'),
            'bill_date': b_date,
            'bill_date_str': b_date.strftime('%Y-%m-%d'),
            'weekday_jp': WEEKDAY_JP[b_date.weekday()],
            'status': status,
            'is_paid': (status == 'paid'),
            'payment_method': method_code,
            'payment_method_label': BILL_METHOD_LABELS.get(method_code, method_code),
            'memo': payload.get('memo', ''),
            'receipt_image': receipt_data,
            'has_receipt': bool(receipt_data),
        }
        all_bills.append(item)

        if b_date_str.startswith(ym_prefix):
            month_bills.append(item)
            if status == 'paid':
                paid_total += amount
            else:
                unpaid_total += amount
                unpaid_count += 1
            cat_totals[cat_code] = cat_totals.get(cat_code, 0) + amount

    month_bills.sort(key=lambda x: (x['is_paid'], x['bill_date_str']), reverse=False)
    month_total = paid_total + unpaid_total
    net_balance = monthly_total_pay_raw - month_total
    expense_ratio_pct = min(100, int(round((month_total / max(1, monthly_total_pay_raw)) * 100))) if monthly_total_pay_raw > 0 else 0

    cat_breakdown = []
    for k, label in BILL_CATEGORY_LABELS.items():
        val = cat_totals.get(k, 0)
        pct = min(100, int(round((val / max(1, month_total)) * 100))) if month_total > 0 else 0
        cat_breakdown.append({
            'code': k,
            'label': label,
            'amount_fmt': f"{val:,}",
            'pct': pct,
        })

    return {
        'bill_items': month_bills,
        'bills_month_total_fmt': f"{month_total:,}",
        'bills_paid_total_fmt': f"{paid_total:,}",
        'bills_unpaid_total_fmt': f"{unpaid_total:,}",
        'bills_unpaid_count': unpaid_count,
        'bills_net_balance_raw': net_balance,
        'bills_net_balance_fmt': f"{net_balance:,}",
        'bills_expense_ratio_pct': expense_ratio_pct,
        'bills_cat_breakdown': cat_breakdown,
    }


def save_bill_item(request):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '').strip()
        return_tab = request.POST.get('return_tab', 'bills').strip()
        bill_id = request.POST.get('bill_id', '').strip()

        title = request.POST.get('title', '').strip() or '支出・請求'
        amount = max(0, safe_int(request.POST.get('amount'), 0))
        category = request.POST.get('category', 'food').strip()
        bill_date_str = request.POST.get('bill_date', '').strip() or date.today().strftime('%Y-%m-%d')
        status = request.POST.get('status', 'paid').strip()
        payment_method = request.POST.get('payment_method', 'cash_ic').strip()
        memo = request.POST.get('memo', '').strip()
        receipt_image = request.POST.get('receipt_image', '').strip()
        clear_receipt = (request.POST.get('clear_receipt', '') == '1')

        payload = {
            'title': title,
            'amount': amount,
            'category': category,
            'bill_date': bill_date_str,
            'status': status,
            'payment_method': payment_method,
            'memo': memo,
            'receipt_image': '' if clear_receipt else receipt_image,
        }

        if bill_id:
            log = AICommandLog.objects.filter(pk=safe_int(bill_id), user_command__startswith=BILL_PREFIX).first()
            if log:
                if not receipt_image and not clear_receipt:
                    try:
                        old_data = json.loads(log.ai_action_summary)
                        payload['receipt_image'] = old_data.get('receipt_image', '')
                    except Exception:
                        pass
                log.user_command = f"{BILL_PREFIX} {bill_date_str} {title}"[:250]
                log.ai_action_summary = json.dumps(payload, ensure_ascii=False)
                log.save()
                messages.success(request, f"支出・請求「{title}」（¥{amount:,}）を更新しました。")
                return redirect_with_state(bill_date_str[:7], return_tab)

        AICommandLog.objects.create(
            user_command=f"{BILL_PREFIX} {bill_date_str} {title}"[:250],
            ai_action_summary=json.dumps(payload, ensure_ascii=False),
        )
        status_label = "支払済" if status == 'paid' else "未払（請求中）"
        messages.success(request, f"「{title}」¥{amount:,}（{status_label}）を登録しました。")
        return redirect_with_state(bill_date_str[:7], return_tab)
    return redirect('dashboard')


def toggle_bill_status(request, pk):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '')
        return_tab = request.POST.get('return_tab', 'bills')
        log = AICommandLog.objects.filter(pk=pk, user_command__startswith=BILL_PREFIX).first()
        if log:
            try:
                data = json.loads(log.ai_action_summary)
                cur_st = data.get('status', 'paid')
                new_st = 'unpaid' if cur_st == 'paid' else 'paid'
                data['status'] = new_st
                log.ai_action_summary = json.dumps(data, ensure_ascii=False)
                log.save()
                st_label = '支払済' if new_st == 'paid' else '未払'
                msg = f"「{data.get('title', '')}」を【{st_label}】に更新しました。"
                if is_ajax_request(request):
                    return JsonResponse({'ok': True, 'status': new_st, 'status_label': st_label, 'message': msg})
                messages.success(request, msg)
            except Exception:
                pass
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


def delete_bill_item(request, pk):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '')
        return_tab = request.POST.get('return_tab', 'bills')
        AICommandLog.objects.filter(pk=pk, user_command__startswith=BILL_PREFIX).delete()
        messages.info(request, "支出・レシート記録を削除しました。")
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


def export_bills_csv(request):
    req_month = request.GET.get('month', '')
    sel_year, sel_month = parse_year_month(req_month)
    selected_ym = f"{sel_year:04d}-{sel_month:02d}"
    bills_data = get_monthly_bills_data(sel_year, sel_month, 0)

    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="LifeNote_Bills_{selected_ym}.csv"'
    response.write('\ufeff')

    writer = csv.writer(response)
    writer.writerow(['LifeNote 支出・請求（Bills）明細', f'対象月: {sel_year}年{sel_month}月'])
    writer.writerow([])
    writer.writerow(['日付', '曜日', 'カテゴリ', '項目・支払先', '金額(円)', '状態', '決済方法', 'レシート画像', 'メモ'])

    for b in bills_data['bill_items']:
        writer.writerow([
            b['bill_date_str'],
            b['weekday_jp'],
            safe_csv_cell(b['category_label']),
            safe_csv_cell(b['title']),
            b['amount'],
            '支払済' if b['is_paid'] else '未払（請求中）',
            safe_csv_cell(b['payment_method_label']),
            'あり' if b['has_receipt'] else 'なし',
            safe_csv_cell(b['memo']),
        ])

    writer.writerow([])
    writer.writerow(['支払済 合計', f"¥{bills_data['bills_paid_total_fmt']}", '未払 合計', f"¥{bills_data['bills_unpaid_total_fmt']}", '月間総支出', f"¥{bills_data['bills_month_total_fmt']}"])
    return response

# ==========================================
# ⌨️ 日本語タイピング道場 ＆ 💻 コーディング道場
# ==========================================
def typing_practice(request):
    today = date.today()
    typing_logs = AICommandLog.objects.filter(user_command__startswith='[Practice:Typing]')[:12]
    today_typing_count = AICommandLog.objects.filter(
        user_command__startswith='[Practice:Typing]',
        created_at__date=today
    ).count()
    return render(request, 'planner_app/typing.html', {
        'today': today,
        'typing_logs': typing_logs,
        'today_typing_count': today_typing_count,
    })


def coding_practice(request):
    today = timezone.localdate()
    coding_logs = AICommandLog.objects.filter(user_command__startswith='[Practice:Coding]')[:12]
    today_coding_count = AICommandLog.objects.filter(
        user_command__startswith='[Practice:Coding]',
        created_at__date=today
    ).count()
    setting = MonthlySetting.objects.exclude(gemini_api_key="").first() or MonthlySetting.objects.first()
    return render(request, 'planner_app/coding.html', {
        'today': today,
        'coding_logs': coding_logs,
        'today_coding_count': today_coding_count,
        'has_api_key': bool(setting and setting.gemini_api_key),
    })

def api_record_practice(request):
    if request.method == 'POST':
        try:
            body = json.loads(request.body.decode('utf-8'))
            mode = str(body.get('mode') or 'Typing')
            title = str(body.get('title') or '').strip()
            summary = str(body.get('summary') or '').strip()

            AICommandLog.objects.create(
                user_command=f"[Practice:{mode}] {title}"[:300],
                ai_action_summary=summary[:500]
            )
            return JsonResponse({'ok': True, 'message': '練習記録を保存しました（草グラフに反映されました）'})
        except Exception as e:
            return JsonResponse({'ok': False, 'error': str(e)}, status=400)
    return JsonResponse({'ok': False}, status=405)


_FORBIDDEN_SQL_SCHEMA_RE = re.compile(
    r'\b(ATTACH|DETACH|PRAGMA|VACUUM|LOAD_EXTENSION)\b',
    re.IGNORECASE,
)


def run_sql_in_memory_judge(user_sql, sql_schema, expected_rows):
    start_t = time_module.perf_counter()
    if _FORBIDDEN_SQL_SCHEMA_RE.search(sql_schema or ''):
        return JsonResponse({'ok': False, 'error': 'セキュリティ保護のため、許可されていないSQL構文が含まれています。'})

    conn = sqlite3.connect(':memory:')
    try:
        cur = conn.cursor()
        cur.executescript(sql_schema)
        conn.commit()

        # ユーザーSQL実行前に読み取り専用へロック（ATTACH/書き込みをすべて拒否）
        allowed_actions = {
            sqlite3.SQLITE_SELECT,
            sqlite3.SQLITE_READ,
            sqlite3.SQLITE_FUNCTION,
            getattr(sqlite3, 'SQLITE_RECURSIVE', 33),
        }

        def _readonly_authorizer(action_code, arg1, arg2, db_name, trigger_name):
            return sqlite3.SQLITE_OK if action_code in allowed_actions else sqlite3.SQLITE_DENY

        conn.set_authorizer(_readonly_authorizer)

        clean_sql = user_sql.strip().rstrip(';')
        if not clean_sql.upper().startswith(('SELECT', 'WITH')):
            return JsonResponse({
                'ok': False,
                'error': 'SELECT句 または WITH句（共通テーブル式）で始まるクエリを記述してください。'
            })

        cur.execute(clean_sql)
        actual_rows = [list(row) for row in cur.fetchall()]
        norm_actual = [
            [round(v, 2) if isinstance(v, float) else v for v in r]
            for r in actual_rows
        ]
        norm_expected = [
            [round(v, 2) if isinstance(v, float) else v for v in r]
            for r in expected_rows
        ]

        passed = (norm_actual == norm_expected)
        elapsed_ms = round((time_module.perf_counter() - start_t) * 1000, 2)
        results = [{
            'case_num': 1,
            'desc': 'インメモリRDBMS 実機クエリ検証',
            'passed': passed,
            'expected': json.dumps(norm_expected, ensure_ascii=False),
            'actual': json.dumps(norm_actual, ensure_ascii=False),
        }]
        return JsonResponse({
            'ok': True,
            'all_passed': passed,
            'elapsed_ms': elapsed_ms,
            'results': results,
            'stdout': f"取得行数: {len(norm_actual)} 件",
        })
    except Exception as e:
        return JsonResponse({'ok': False, 'error': f'SQL実行エラー: {str(e)}'})
    finally:
        conn.close()


_ISOLATED_PY_RUNNER = r'''
import collections, copy, functools, heapq, io, itertools, json, math, re, sys, time
from contextlib import redirect_stdout
try:
    import resource
    resource.setrlimit(resource.RLIMIT_CPU, (2, 2))
except Exception:
    pass

ALLOWED_MODS = {
    'collections': collections, 'math': math, 're': re,
    'heapq': heapq, 'itertools': itertools, 'functools': functools, 'copy': copy,
}

def safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    if name in ALLOWED_MODS:
        return ALLOWED_MODS[name]
    raise ImportError(f"モジュール '{name}' は使用できません。")

data = json.loads(sys.stdin.read())
user_code = data['code']
func_name = data['func_name']
test_cases = data['test_cases']

safe_builtins = {
    '__import__': safe_import,
    'abs': abs, 'all': all, 'any': any, 'bin': bin, 'bool': bool,
    'chr': chr, 'dict': dict, 'divmod': divmod, 'enumerate': enumerate,
    'filter': filter, 'float': float, 'frozenset': frozenset, 'hex': hex,
    'int': int, 'isinstance': isinstance, 'len': len, 'list': list,
    'map': map, 'max': max, 'min': min, 'next': next, 'oct': oct,
    'ord': ord, 'pow': pow, 'print': print, 'range': range, 'repr': repr,
    'reversed': reversed, 'round': round, 'set': set, 'slice': slice,
    'sorted': sorted, 'str': str, 'sum': sum, 'tuple': tuple, 'zip': zip,
    'Exception': Exception, 'ValueError': ValueError, 'KeyError': KeyError,
    'IndexError': IndexError, 'TypeError': TypeError, 'ZeroDivisionError': ZeroDivisionError,
}
env = {
    '__builtins__': safe_builtins,
    'math': math, 're': re, 'collections': collections,
    'defaultdict': collections.defaultdict, 'Counter': collections.Counter,
    'OrderedDict': collections.OrderedDict, 'deque': collections.deque,
    'heapq': heapq, 'itertools': itertools, 'functools': functools,
    'lru_cache': functools.lru_cache,
}
stdout_buf = io.StringIO()
t0 = time.perf_counter()
try:
    with redirect_stdout(stdout_buf):
        exec(user_code, env)
    if func_name not in env:
        print(json.dumps({'ok': False, 'error': f'関数またはクラス `{func_name}` が見つかりません。', 'stdout': stdout_buf.getvalue()[:1000]}))
        sys.exit(0)
    target = env[func_name]
    results, all_passed = [], True
    for idx, tc in enumerate(test_cases, start=1):
        inp, expected, desc = tc.get('input', []), tc.get('expected'), tc.get('desc', f'Test Case {idx}')
        try:
            with redirect_stdout(stdout_buf):
                if isinstance(inp, dict) and inp.get('_type') == 'class_ops':
                    inst = target(*inp.get('init', []))
                    actual = [getattr(inst, op)(*args) for op, args in inp.get('ops', [])]
                else:
                    args_copy = copy.deepcopy(inp)
                    actual = target(*args_copy) if isinstance(args_copy, list) else target(args_copy)
            passed = (actual == expected)
            if not passed:
                all_passed = False
            results.append({'case_num': idx, 'desc': desc, 'passed': passed, 'expected': repr(expected), 'actual': repr(actual)})
        except Exception as ex:
            all_passed = False
            results.append({'case_num': idx, 'desc': desc, 'passed': False, 'expected': repr(expected), 'actual': f'RuntimeError: {ex}'})
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    print(json.dumps({'ok': True, 'all_passed': all_passed, 'elapsed_ms': elapsed_ms, 'results': results, 'stdout': stdout_buf.getvalue()[:1000]}))
except SyntaxError as se:
    print(json.dumps({'ok': False, 'error': f'構文エラー (SyntaxError): {se.lineno}行目付近 — {se.msg}'}))
except Exception as e:
    print(json.dumps({'ok': False, 'error': f'実行エラー: {e}'}))
'''


@require_POST
def api_run_python_code(request):
    try:
        body = json.loads(request.body.decode('utf-8'))
        lang = str(body.get('lang') or 'python').lower()
        user_code = str(body.get('code') or '')
        func_name = str(body.get('func_name') or 'solve').strip()
        test_cases = body.get('test_cases') or []

        if lang == 'sql' and body.get('sql_schema'):
            return run_sql_in_memory_judge(
                user_code,
                str(body.get('sql_schema')),
                body.get('expected_rows') or []
            )

        if lang != 'python':
            return JsonResponse({
                'ok': False,
                'error': f'サーバー側ジャッジは Python / SQL のみ対応しています（{lang} はブラウザ側チェックを使用してください）。'
            }, status=400)

        payload = json.dumps({
            'code': user_code,
            'func_name': func_name,
            'test_cases': test_cases,
        })
        proc = subprocess.run(
            [sys.executable, '-I', '-c', _ISOLATED_PY_RUNNER],
            input=payload,
            text=True,
            capture_output=True,
            timeout=3,
        )
        if not proc.stdout.strip():
            return JsonResponse({'ok': False, 'error': f'実行に失敗しました: {proc.stderr[:300]}'})
        return JsonResponse(json.loads(proc.stdout))
    except subprocess.TimeoutExpired:
        return JsonResponse({'ok': False, 'error': '実行時間制限（3秒）を超過しました。無限ループになっていないか確認してください。'})
    except Exception as e:
        return JsonResponse({'ok': False, 'error': f'実行エラー: {str(e)}'})


def run_sql_in_memory_judge(user_sql, sql_schema, expected_rows):
    start_t = time_module.perf_counter()
    conn = sqlite3.connect(':memory:')
    try:
        cur = conn.cursor()
        cur.executescript(sql_schema)
        conn.commit()

        clean_sql = user_sql.strip().rstrip(';')
        if not clean_sql.upper().startswith(('SELECT', 'WITH')):
            return JsonResponse({
                'ok': False,
                'error': 'SELECT句 または WITH句（共通テーブル式）で始まるクエリを記述してください。'
            })

        cur.execute(clean_sql)
        actual_rows = [list(row) for row in cur.fetchall()]
        norm_actual = [
            [round(v, 2) if isinstance(v, float) else v for v in r]
            for r in actual_rows
        ]
        norm_expected = [
            [round(v, 2) if isinstance(v, float) else v for v in r]
            for r in expected_rows
        ]

        passed = (norm_actual == norm_expected)
        elapsed_ms = round((time_module.perf_counter() - start_t) * 1000, 2)
        results = [{
            'case_num': 1,
            'desc': 'インメモリRDBMS 実機クエリ検証',
            'passed': passed,
            'expected': json.dumps(norm_expected, ensure_ascii=False),
            'actual': json.dumps(norm_actual, ensure_ascii=False),
        }]
        return JsonResponse({
            'ok': True,
            'all_passed': passed,
            'elapsed_ms': elapsed_ms,
            'results': results,
            'stdout': f"取得行数: {len(norm_actual)} 件",
        })
    except Exception as e:
        return JsonResponse({'ok': False, 'error': f'SQL実行エラー: {str(e)}'})
    finally:
        conn.close()


def api_run_python_code(request):
    if request.method != 'POST':
        return JsonResponse({'ok': False}, status=405)

    try:
        body = json.loads(request.body.decode('utf-8'))
        lang = str(body.get('lang') or 'python').lower()
        user_code = str(body.get('code') or '')
        func_name = str(body.get('func_name') or 'solve').strip()
        test_cases = body.get('test_cases') or []

        if lang == 'sql' and body.get('sql_schema'):
            return run_sql_in_memory_judge(
                user_code,
                str(body.get('sql_schema')),
                body.get('expected_rows') or []
            )

        forbidden_patterns = [
            r'\bimport\s+(os|sys|subprocess|shutil|socket|urllib|http|pathlib|ctypes|multiprocessing)\b',
            r'\b(open|eval|exec|compile)\s*\(',
        ]
        for pat in forbidden_patterns:
            if re.search(pat, user_code):
                return JsonResponse({
                    'ok': False,
                    'error': 'セキュリティ保護のため、ファイル操作・外部通信・システム関数は使用できません。'
                })

        safe_builtins = {
            '__import__': safe_custom_import,
            'abs': abs, 'all': all, 'any': any, 'ascii': ascii, 'bin': bin,
            'bool': bool, 'bytearray': bytearray, 'bytes': bytes, 'callable': callable,
            'chr': chr, 'classmethod': classmethod, 'complex': complex, 'dict': dict,
            'divmod': divmod, 'enumerate': enumerate, 'filter': filter, 'float': float,
            'format': format, 'frozenset': frozenset, 'getattr': getattr, 'hasattr': hasattr,
            'hash': hash, 'hex': hex, 'id': id, 'int': int, 'isinstance': isinstance,
            'issubclass': issubclass, 'iter': iter, 'len': len, 'list': list, 'map': map,
            'max': max, 'min': min, 'next': next, 'object': object, 'oct': oct,
            'ord': ord, 'pow': pow, 'print': print, 'property': property, 'range': range,
            'repr': repr, 'reversed': reversed, 'round': round, 'set': set, 'slice': slice,
            'sorted': sorted, 'staticmethod': staticmethod, 'str': str, 'sum': sum,
            'super': super, 'tuple': tuple, 'type': type, 'zip': zip,
            'Exception': Exception, 'ValueError': ValueError, 'KeyError': KeyError,
            'IndexError': IndexError, 'TypeError': TypeError, 'ZeroDivisionError': ZeroDivisionError,
        }

        sandbox_globals = {
            '__builtins__': safe_builtins,
            'math': math,
            're': re,
            'collections': collections,
            'defaultdict': collections.defaultdict,
            'Counter': collections.Counter,
            'OrderedDict': collections.OrderedDict,
            'deque': collections.deque,
            'heapq': heapq,
            'itertools': itertools,
            'functools': functools,
            'lru_cache': functools.lru_cache,
        }

        stdout_buf = io.StringIO()
        start_t = time_module.perf_counter()

        with redirect_stdout(stdout_buf):
            exec(user_code, sandbox_globals)

        if func_name not in sandbox_globals:
            return JsonResponse({
                'ok': False,
                'error': f'関数またはクラス `{func_name}` が見つかりません。定義名をそのまま維持してください。',
                'stdout': stdout_buf.getvalue()[:1000]
            })

        target_obj = sandbox_globals[func_name]
        results = []
        all_passed = True

        for idx, tc in enumerate(test_cases, start=1):
            inp = tc.get('input', [])
            expected = tc.get('expected')
            desc = tc.get('desc', f'Test Case {idx}')
            try:
                with redirect_stdout(stdout_buf):
                    if isinstance(inp, dict) and inp.get('_type') == 'class_ops':
                        init_args = inp.get('init', [])
                        ops = inp.get('ops', [])
                        instance = target_obj(*init_args)
                        actual = []
                        for op_name, op_args in ops:
                            method = getattr(instance, op_name)
                            actual.append(method(*op_args))
                    else:
                        args_copy = copy.deepcopy(inp)
                        if isinstance(args_copy, list):
                            actual = target_obj(*args_copy)
                        else:
                            actual = target_obj(args_copy)

                passed = (actual == expected)
                if not passed:
                    all_passed = False
                results.append({
                    'case_num': idx,
                    'desc': desc,
                    'passed': passed,
                    'expected': repr(expected),
                    'actual': repr(actual),
                })
            except Exception as ex:
                all_passed = False
                results.append({
                    'case_num': idx,
                    'desc': desc,
                    'passed': False,
                    'expected': repr(expected),
                    'actual': f'RuntimeError: {str(ex)}',
                })

        elapsed_ms = round((time_module.perf_counter() - start_t) * 1000, 2)
        return JsonResponse({
            'ok': True,
            'all_passed': all_passed,
            'elapsed_ms': elapsed_ms,
            'results': results,
            'stdout': stdout_buf.getvalue()[:1000],
        })
    except SyntaxError as se:
        return JsonResponse({
            'ok': False,
            'error': f'構文エラー (SyntaxError): {se.lineno}行目付近 — {se.msg}\n{se.text or ""}'
        })
    except Exception as e:
        return JsonResponse({'ok': False, 'error': f'実行エラー: {str(e)}'})


def api_generate_coding_problem(request):
    if request.method != 'POST':
        return JsonResponse({'ok': False}, status=405)

    try:
        body = json.loads(request.body.decode('utf-8'))
        lang = str(body.get('lang') or 'python').lower()
        level = str(body.get('level') or 'beginner').lower()
        topic = str(body.get('topic') or '就活コーディング試験頻出問題').strip()
        custom_api_key = sanitize_api_key(body.get('api_key', ''))

        setting = MonthlySetting.objects.exclude(gemini_api_key="").first()
        api_key = custom_api_key or sanitize_api_key(setting.gemini_api_key if setting else "")

        level_names = {
            'beginner': '初級（基本データ構造・ループ・集計）',
            'intermediate': '中級（ハッシュマップ・二分探索・JOIN・非同期）',
            'advanced': '上級（動的計画法・ウィンドウ関数・優先度付きキュー）',
            'expert': '高級（検索エンジン・キャッシュ設計・高度なクエリ最適化）',
        }
        lv_label = level_names.get(level, '中級')

        if api_key:     
            ssl_ctx = ssl.create_default_context()
            models_to_try = get_available_gemini_models(api_key, ssl_ctx)

            prompt = f"""
あなたはIT・コンサル企業の技術面接官・アルゴリズム出題AIです。
プログラミング言語「{lang.upper()}」、難易度「{lv_label}」、テーマ「{topic}」のコーディング演習問題を1問作成し、必ず以下のJSON形式のみで出力してください。

{{
  "title": "✨ [AI生成] 問題タイトル（{topic}）",
  "lang": "{lang}",
  "level": "{level}",
  "func_name": "solve",
  "big_o": "O(N)",
  "description": "問題文（入力・出力の仕様と具体例をわかりやすく記述）",
  "io_example": "入力例と出力例",
  "hint": "解法のヒントと使うべきデータ構造",
  "interview_tip": "🇯🇵 面接ポイント：日本の面接でのアピール解説\\n🇬🇧 English: 英語での簡潔なアピールフレーズ",
  "starter_code": "初期コード",
  "solution_code": "模範解答の完全なコード",
  "required_tokens": ["必須キーワード1", "必須キーワード2"],
  "test_cases": [
    {{"desc": "テストケース1", "input": [[1, 2, 3]], "expected": 6}},
    {{"desc": "テストケース2", "input": [[10, 20]], "expected": 30}}
  ]
}}
"""
            for m_name in models_to_try[:3]:
                url = build_gemini_endpoint_url(f"models/{m_name}:generateContent", api_key)
                payload = {
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.5, "responseMimeType": "application/json"}
                }
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode('utf-8'),
                    headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                    method="POST"
                )
                try:
                    with urllib.request.urlopen(req, timeout=18, context=ssl_ctx) as res:
                        res_data = json.loads(res.read().decode('utf-8'))
                        parts = res_data.get('candidates', [{}])[0].get('content', {}).get('parts', [])
                        raw_text = "".join(p.get('text', '') for p in parts).strip()
                        jm = re.search(r'\{[\s\S]*\}', raw_text)
                        if jm:
                            prob = json.loads(jm.group(0))
                            prob['lang'] = lang
                            prob['level'] = level
                            return JsonResponse({'ok': True, 'problem': prob, 'source': m_name})
                except Exception:
                    continue

        fallback_templates = {
            'python': {
                "title": f"✨ [カスタム生成] {topic} — 閾値フィルタと合計算出",
                "lang": "python",
                "level": level,
                "func_name": "solve",
                "big_o": "O(N)",
                "description": f"テーマ「{topic}」の実践問題です。\n整数リスト nums と整数 threshold が与えられます。要素が threshold より大きい数値のみの合計値を返す関数 solve(nums, threshold) を実装してください。",
                "io_example": "入力: nums = [10, 5, 20, 3, 15], threshold = 8 -> 出力: 45",
                "hint": "ジェネレータ式 sum(x for x in nums if x > threshold) を使うとメモリ効率 O(1)・時間計算量 O(N) で計算できます。",
                "interview_tip": "🇯🇵 面接ポイント：リスト内包表記ではなくジェネレータ式を sum() に渡すことで、中間リストを作らず空間計算量 O(1) で処理できる点をアピールできます。",
                "starter_code": "def solve(nums, threshold):\n    # ここにPythonコードを実装してください\n    pass",
                "solution_code": "def solve(nums, threshold):\n    return sum(x for x in nums if x > threshold)",
                "test_cases": [
                    {"desc": "基本ケース", "input": [[10, 5, 20, 3, 15], 8], "expected": 45},
                    {"desc": "該当なし", "input": [[1, 2, 3], 10], "expected": 0}
                ]
            },
            'java': {
                "title": f"✨ [カスタム生成] {topic} — 文字列の母音カウント（Java実装）",
                "lang": "java",
                "level": level,
                "func_name": "countVowels",
                "big_o": "O(N)",
                "description": f"テーマ「{topic}」のJava実装問題です。\n文字列 s の中に含まれる母音（a, e, i, o, u ※大文字小文字問わず）の個数を返すメソッド countVowels(String s) を実装してください。",
                "io_example": "入力: 'Education' -> 出力: 5",
                "hint": "s.toLowerCase().toCharArray() でループし、\"aeiou\".indexOf(ch) != -1 で判定します。",
                "interview_tip": "🇯🇵 面接ポイント：大文字・小文字の正規化（toLowerCase()）を入れると実務評価が上がります。",
                "starter_code": "import java.util.*;\n\npublic class Solution {\n    public static int countVowels(String s) {\n        // ここにJavaコードを実装してください\n        return 0;\n    }\n}",
                "solution_code": "import java.util.*;\n\npublic class Solution {\n    public static int countVowels(String s) {\n        int count = 0;\n        for (char c : s.toLowerCase().toCharArray()) {\n            if (\"aeiou\".indexOf(c) != -1) {\n                count++;\n            }\n        }\n        return count;\n    }\n}",
                "required_tokens": ["toLowerCase", "for", "return"]
            },
            'sql': {
                "title": f"✨ [カスタム生成] {topic} — 高額商品のカテゴリ別集計クエリ",
                "lang": "sql",
                "level": level,
                "func_name": "sql",
                "big_o": "O(N)",
                "description": f"テーマ「{topic}」のSQL演習です。\n商品テーブル products(id, name, category, price) から、price >= 1000 の商品を対象に、category ごとの商品数 cnt を集計し、商品数の多い順（降順）で取得するSQLを記述してください。",
                "io_example": "IT | 2\nBook | 1",
                "hint": "WHERE price >= 1000 で絞り込んだ後、GROUP BY category と ORDER BY cnt DESC を使います。",
                "interview_tip": "🇯🇵 面接ポイント：集計前に WHERE 句で不要な行を落としておくことで、グループ化のコストを最小化できます。",
                "starter_code": "SELECT category, COUNT(*) AS cnt\nFROM products\n-- ここに WHERE / GROUP BY / ORDER BY を記述してください\n;",
                "solution_code": "SELECT category, COUNT(*) AS cnt\nFROM products\nWHERE price >= 1000\nGROUP BY category\nORDER BY cnt DESC;",
                "sql_schema": "CREATE TABLE products (id INT, name TEXT, category TEXT, price INT); INSERT INTO products VALUES (1,'A','IT',1500),(2,'B','IT',2000),(3,'C','Book',800),(4,'D','Book',1200),(5,'E','IT',500);",
                "expected_rows": [["IT", 2], ["Book", 1]],
                "required_tokens": ["SELECT", "COUNT", "WHERE", "GROUP BY", "ORDER BY"]
            },
            'javascript': {
                "title": f"✨ [カスタム生成] {topic} — 重複なしユニーク配列の抽出",
                "lang": "javascript",
                "level": level,
                "func_name": "solve",
                "big_o": "O(N)",
                "description": f"テーマ「{topic}」のJavaScript演習です。\n数値配列 nums から重複を取り除き、元の出現順序を保った配列を返す関数 solve(nums) を ES6 の Set を使って実装してください。",
                "io_example": "入力: [3, 1, 2, 3, 2, 4] -> 出力: [3, 1, 2, 4]",
                "hint": "Array.from(new Set(nums)) またはスプレッド構文 [...new Set(nums)] で O(N) で実装できます。",
                "interview_tip": "🇯🇵 面接ポイント：Set を使えば O(N) で順序を維持したまま重複除去できます。",
                "starter_code": "function solve(nums) {\n    // Set を使って重複を除去してください\n    return [];\n}",
                "solution_code": "function solve(nums) {\n    return [...new Set(nums)];\n}",
                "test_cases": [
                    {"desc": "重複除去テスト", "input": [[3, 1, 2, 3, 2, 4]], "expected": [3, 1, 2, 4]},
                    {"desc": "空配列テスト", "input": [[]], "expected": []}
                ]
            }
        }
        return JsonResponse({
            'ok': True,
            'problem': fallback_templates.get(lang, fallback_templates['python']),
            'source': 'local_generator'
        })
    except Exception as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)


# ==========================================
# メインダッシュボード
# ==========================================
def dashboard(request):
    today = timezone.localdate()
    req_month = request.GET.get('month', '')
    active_tab = request.GET.get('tab', 'overview')
    ai_drawer_open = (request.GET.get('ai', '') == '1')
    sel_year, sel_month = parse_year_month(req_month)
    selected_ym = f"{sel_year:04d}-{sel_month:02d}"
    prev_ym, next_ym = get_prev_next_month(sel_year, sel_month)

    monthly_setting = get_or_init_monthly_setting(selected_ym, prev_ym)
    today_weekday_jp = WEEKDAY_JP[today.weekday()] + '曜日'

    holiday_date_map = build_holiday_date_map(sel_year)
    school_holidays = list(SchoolHoliday.objects.all())

    pay_start, pay_end = get_pay_period_dates(sel_year, sel_month, monthly_setting.pay_cycle)

    pay_period_days = []
    cur_p = pay_start
    while cur_p <= pay_end:
        pay_period_days.append({
            'date': cur_p,
            'date_str': cur_p.strftime('%Y-%m-%d'),
            'weekday_num': cur_p.weekday(),
            'label': f"{cur_p.month}/{cur_p.day}({WEEKDAY_JP[cur_p.weekday()]})",
            'is_weekend': cur_p.weekday() >= 5,
        })
        cur_p += timedelta(days=1)

    all_shifts_list = list(PartTimeShift.objects.all().order_by('shift_date', 'start_time'))
    pay_period_shifts = [s for s in all_shifts_list if pay_start <= s.shift_date <= pay_end]
    calendar_month_shifts = [s for s in all_shifts_list if s.shift_date.year == sel_year and s.shift_date.month == sel_month]

    monthly_wage_only = sum(s.wage_pay for s in pay_period_shifts)
    fixed_transport_fee = monthly_setting.fixed_transport_fee
    monthly_total_pay = monthly_wage_only + fixed_transport_fee
    monthly_hours = round(sum(s.work_hours for s in pay_period_shifts), 1)
    monthly_shift_count = len(pay_period_shifts)

    estimated_withholding_tax = int(round((monthly_wage_only - 88000) * 0.03063)) if monthly_wage_only > 88000 else 0
    estimated_net_pay = monthly_total_pay - estimated_withholding_tax

    cal_month_wage = sum(s.wage_pay for s in calendar_month_shifts)
    cal_month_hours = round(sum(s.work_hours for s in calendar_month_shifts), 1)

    start_of_week = today - timedelta(days=today.weekday())
    end_of_week = start_of_week + timedelta(days=6)
    week_shifts = [s for s in all_shifts_list if start_of_week <= s.shift_date <= end_of_week]
    weekly_hours = round(sum(s.work_hours for s in week_shifts), 1)

    year_shifts = [s for s in all_shifts_list if s.shift_date.year == sel_year]
    yearly_wage_pay = sum(s.wage_pay for s in year_shifts)
    # シフト実績が存在する月だけの固定交通費を集計（閲覧しただけの未来月を含めない）
    active_shift_yms = {s.shift_date.strftime('%Y-%m') for s in year_shifts}
    year_settings = MonthlySetting.objects.filter(target_month__in=active_shift_yms)
    yearly_transport_total = sum(ms.fixed_transport_fee for ms in year_settings)
    yearly_total_pay = yearly_wage_pay + yearly_transport_total

    # 2026年（令和8年）基準：税法上の扶養控除136万円（社保扶養130万円／本人所得税178万円）
    ANNUAL_TAX_WALL = 1360000
    wall_103_percent = min(100, int((yearly_wage_pay / ANNUAL_TAX_WALL) * 100))
    remaining_to_103 = max(0, ANNUAL_TAX_WALL - yearly_wage_pay)

    wage_rate = max(1, monthly_setting.default_hourly_wage)
    remaining_hours_to_103 = round(remaining_to_103 / wage_rate, 1)
    remaining_shifts_to_103 = round(remaining_hours_to_103 / 5.0, 1)
    if sel_year > today.year:
        months_left_in_year = 12
    elif sel_year < today.year:
        months_left_in_year = 1
    else:
        months_left_in_year = max(1, 12 - today.month + 1)
    safe_monthly_pace_to_103 = int(round(remaining_to_103 / months_left_in_year))

    all_db_courses = list(Course.objects.all().order_by('class_date', 'period'))
    scheduled_courses_list = [c for c in all_db_courses if c.period in (1, 2, 3)]
    month_courses = [c for c in scheduled_courses_list if c.class_date.year == sel_year and c.class_date.month == sel_month]

    all_exams = list(ExamTask.objects.all().order_by('is_completed', 'target_date', 'target_time'))
    month_exams = [e for e in all_exams if e.target_date.year == sel_year and e.target_date.month == sel_month]
    saturday_unit_exams = [e for e in month_exams if e.category == 'unit_exam' or e.target_date.weekday() == 5]

    subject_summary_map = {}
    for c in all_db_courses:
        u_name = _strip_course_number(c.unified_name)
        if not u_name:
            continue

        existing_key = next((k for k in subject_summary_map.keys() if is_same_subject_group(k, u_name)), None)
        if existing_key:
            u_key = existing_key
        else:
            u_key = u_name
            subject_summary_map[u_key] = {
                'name': u_key,
                'raw_names': [],
                'has_unit_exam': c.has_unit_exam,
                'credits': c.credits if c.has_unit_exam else 0,
                'teacher': c.teacher,
                'color': c.color,
                'period': c.period if c.period in (1, 2, 3) else 1,
                'total_sessions': 0,
                'attended': 0,
                'absent': 0,
                'scheduled': 0,
                'attendance_rate': 100,
                'absence_alert': 'ok',
                'remaining_safe_absences': 3,
                'course_sessions': [],
                'unit_exams': [],
                'assignments': [],
                'unit_exam_obj': None,
                'exam_completed': False,
            }

        if c.period in (1, 2, 3):
            subject_summary_map[u_key]['course_sessions'].append(c)
            if c.name not in subject_summary_map[u_key]['raw_names']:
                subject_summary_map[u_key]['raw_names'].append(c.name)
            subject_summary_map[u_key]['total_sessions'] += 1
            if c.status == 'attended':
                subject_summary_map[u_key]['attended'] += 1
            elif c.status == 'absent':
                subject_summary_map[u_key]['absent'] += 1
            else:
                subject_summary_map[u_key]['scheduled'] += 1

    for sub in subject_summary_map.values():
        tot = sub['total_sessions']
        att = sub['attended']
        ab = sub['absent']
        done_cnt = att + ab
        if done_cnt > 0:
            sub['attendance_rate'] = int(round((att / done_cnt) * 100))
        else:
            sub['attendance_rate'] = 100

        limit_abs = max(2, int(tot // 3)) if tot >= 6 else 2
        sub['remaining_safe_absences'] = max(0, limit_abs - ab)
        if ab >= limit_abs + 1:
            sub['absence_alert'] = 'danger'
        elif ab >= 1 and ab >= limit_abs:
            sub['absence_alert'] = 'warn'
        else:
            sub['absence_alert'] = 'ok'

    # ★レポート＆単位修得試験の紐付け
    unassigned_exams = []
    for e in all_exams:
        e_uname = _strip_course_number(e.unified_subject_name)
        matched_key = next(
            (k for k in subject_summary_map.keys() if is_same_subject_group(k, e_uname) or k in e.title),
            None
        )
        if matched_key:
            if e.category == 'unit_exam':
                subject_summary_map[matched_key]['unit_exams'].append(e)
                if not subject_summary_map[matched_key]['unit_exam_obj']:
                    subject_summary_map[matched_key]['unit_exam_obj'] = e
                if e.is_completed:
                    subject_summary_map[matched_key]['exam_completed'] = True
            else:
                subject_summary_map[matched_key]['assignments'].append(e)
        else:
            unassigned_exams.append(e)

    # ★科目ごとに「レポートあり（試験内容3つを担任提出）」か「レポートなし（試験のみ）」かを判定
    for sub in subject_summary_map.values():
        asgs = sub['assignments']
        has_report = len(asgs) > 0
        sub['has_report'] = has_report

        if not sub['has_unit_exam']:
            sub['report_flow_label'] = 'レポート・試験なし（0単位）'
            sub['report_passed'] = True
        elif not has_report:
            sub['report_flow_label'] = 'レポートなし（試験のみで単位取得）'
            sub['report_passed'] = True
        else:
            if all(a.is_completed or a.progress >= 100 for a in asgs):
                sub['report_flow_label'] = '③ レポート合格済（試験3つ担任提出へ）'
                sub['report_passed'] = True
            elif any(a.progress >= 70 for a in asgs):
                sub['report_flow_label'] = '② レポート大学提出済（結果待ち）'
                sub['report_passed'] = False
            elif any(a.progress >= 30 for a in asgs):
                sub['report_flow_label'] = '① レポート担任提出済'
                sub['report_passed'] = False
            else:
                sub['report_flow_label'] = 'レポート未提出'
                sub['report_passed'] = False

        for ue in sub['unit_exams']:
            ue.has_report_course = has_report

    all_assignments_list = [x for x in all_exams if x.category == 'assignment']
    for e in all_exams:
        if not hasattr(e, 'has_report_course'):
            e_u = _strip_course_number(e.unified_subject_name)
            e.has_report_course = any(
                is_same_subject_group(a.unified_subject_name, e_u) or (e_u and e_u in a.title)
                for a in all_assignments_list
            )
        has_rep = e.has_report_course
        if e.category == 'assignment':
            if e.is_completed or e.progress >= 100:
                e.step_label = '③ レポート合格'
            elif e.progress >= 70:
                e.step_label = '② 大学へ提出済（結果待ち）'
            elif e.progress >= 30:
                e.step_label = '① 担任の先生へ提出済'
            else:
                e.step_label = '作成中（未提出）'
        elif e.category == 'unit_exam':
            if e.is_completed or e.progress >= 100:
                e.step_label = '🎓 試験合格（単位修得済）'
            elif has_rep:
                if e.progress >= 70:
                    e.step_label = '② 本番試験(3つの内1つ)受験済'
                elif e.progress >= 40:
                    e.step_label = '① 試験内容3つ担任確認済'
                else:
                    e.step_label = '試験内容3つ作成中（未提出）'
            else:
                if e.progress >= 50:
                    e.step_label = '受験済（合否結果待ち）'
                else:
                    e.step_label = '受験予定（事前提出なし）'
        else:
            e.step_label = '完了' if e.is_completed else f'進捗 {e.progress}%'

    subject_summaries = sorted(subject_summary_map.values(), key=lambda x: x['name'])

    earned_credits_from_exams = sum(
        item['credits'] for item in subject_summaries if item['has_unit_exam'] and item['exam_completed']
    )
    planned_exam_credits = sum(
        item['credits'] for item in subject_summaries if item['has_unit_exam']
    )
    credit_earned_pct = min(100, int(round((earned_credits_from_exams / max(1, planned_exam_credits)) * 100))) if planned_exam_credits > 0 else 0

    occupied_slots_dict = {
        f"{c.class_date.strftime('%Y-%m-%d')}_{c.period}": c.name
        for c in scheduled_courses_list
    }
    for h_date_str, h_title in holiday_date_map.items():
        for p_num in (1, 2, 3):
            occupied_slots_dict[f"{h_date_str}_{p_num}"] = h_title
    occupied_slots_json = json.dumps(occupied_slots_dict, ensure_ascii=False)

    cal = calendar.Calendar(firstweekday=0)
    month_weeks_raw = cal.monthdatescalendar(sel_year, sel_month)
    weekly_timetables = []

    for w_idx, week_dates in enumerate(month_weeks_raw, start=1):
        mon_to_fri = week_dates[:5]
        sat_date = week_dates[5]
        sun_date = week_dates[6]
        week_course_count = 0
        period_rows = []
        for p in range(1, 4):
            day_cells = []
            for d in mon_to_fri:
                d_str = d.strftime('%Y-%m-%d')
                course_in_slot = next((c for c in scheduled_courses_list if c.class_date == d and c.period == p), None)
                # ★平日の単位修得試験・課題を1〜3限の時間帯に合わせて表示
                exams_in_slot = []
                for e in all_exams:
                    if e.target_date != d or e.category != 'unit_exam':
                        continue
                    if e.target_time is None:
                        if p == 1:
                            exams_in_slot.append(e)
                    elif e.target_time < time(11, 5):
                        if p == 1:
                            exams_in_slot.append(e)
                    elif e.target_time < time(13, 0):
                        if p == 2:
                            exams_in_slot.append(e)
                    else:
                        if p == 3:
                            exams_in_slot.append(e)

                if course_in_slot or exams_in_slot:
                    week_course_count += 1
                day_cells.append({
                    'date': d,
                    'date_str': d_str,
                    'day_label': f"{d.month}/{d.day}({WEEKDAY_JP[d.weekday()]})",
                    'in_month': (d.month == sel_month),
                    'is_today': (d == today),
                    'period': p,
                    'course': course_in_slot,
                    'exams': exams_in_slot,
                    'holiday_title': holiday_date_map.get(d_str, ''),
                })
            period_rows.append({
                'period': p,
                'time_range': PERIOD_TIMES[p],
                'cells': day_cells,
            })

        sat_exams = [e for e in all_exams if e.target_date in (sat_date, sun_date)]
        sat_courses = [c for c in scheduled_courses_list if c.class_date in (sat_date, sun_date)]
        week_course_count += len(sat_courses) + len(sat_exams)

        weekly_timetables.append({
            'week_num': w_idx,
            'week_label': f"第{w_idx}週（{mon_to_fri[0].month}/{mon_to_fri[0].day} – {sat_date.month}/{sat_date.day}）",
            'week_count': week_course_count,
            'weekdays': [
                {
                    'date': d,
                    'date_str': d.strftime('%Y-%m-%d'),
                    'label': f"{d.month}/{d.day} ({WEEKDAY_JP[d.weekday()]})" + (f" {holiday_date_map[d.strftime('%Y-%m-%d')]}" if d.strftime('%Y-%m-%d') in holiday_date_map else ""),
                    'in_month': (d.month == sel_month),
                    'is_today': (d == today),
                }
                for d in mon_to_fri
            ],
            'sat_date': sat_date,
            'sat_date_str': sat_date.strftime('%Y-%m-%d'),
            'sat_label': f"{sat_date.month}/{sat_date.day} (土)",
            'sat_exams': sat_exams,
            'sat_courses': sat_courses,
            'period_rows': period_rows,
        })

    all_fitness_logs = list(FitnessLog.objects.all())
    for fl in all_fitness_logs:
        fl.protein_kcal = fl.protein_g * 4

    month_fitness_logs = [f for f in all_fitness_logs if f.log_date.year == sel_year and f.log_date.month == sel_month]
    fitness_month_count = len(month_fitness_logs)
    fitness_month_minutes = sum(f.duration_min for f in month_fitness_logs)
    fitness_avg_protein = int(round(sum(f.protein_g for f in month_fitness_logs) / fitness_month_count)) if fitness_month_count > 0 else 0
    fitness_protein_goal_rate = min(100, int(round((fitness_avg_protein / 130.0) * 100))) if fitness_avg_protein > 0 else 0

    heatmap_weeks, heatmap_active_days = build_activity_heatmap(
        today, scheduled_courses_list, all_exams, all_shifts_list, all_fitness_logs
    )

    current_week_timeline = build_unified_day_list(
        start_of_week, end_of_week,
        scheduled_courses_list, all_exams, all_shifts_list, all_fitness_logs, today,
        holiday_date_map
    )

    cal_weeks = []
    for week in month_weeks_raw:
        week_row = []
        for d in week:
            d_str = d.strftime('%Y-%m-%d')
            d_courses = [c for c in scheduled_courses_list if c.class_date == d]
            d_shifts = [s for s in all_shifts_list if s.shift_date == d]
            d_exams = [e for e in all_exams if e.target_date == d]
            d_fit = [f for f in all_fitness_logs if f.log_date == d]
            week_row.append({
                'date': d,
                'date_str': d_str,
                'day': d.day,
                'weekday_num': d.weekday(),
                'weekday_jp': WEEKDAY_JP[d.weekday()],
                'in_month': (d.month == sel_month),
                'is_today': (d == today),
                'is_saturday': (d.weekday() == 5),
                'is_sunday': (d.weekday() == 6),
                'courses': d_courses,
                'shifts': d_shifts,
                'exams': d_exams,
                'fitness': d_fit,
                'holiday_title': holiday_date_map.get(d_str, ''),
            })
        cal_weeks.append(week_row)

    _, last_day_num = calendar.monthrange(sel_year, sel_month)
    cal_month_start = date(sel_year, sel_month, 1)
    cal_month_end = date(sel_year, sel_month, last_day_num)

    monthly_unified_days = build_unified_day_list(
        cal_month_start, cal_month_end,
        scheduled_courses_list, all_exams, all_shifts_list, all_fitness_logs, today,
        holiday_date_map
    )
    pay_cycle_unified_days = build_unified_day_list(
        pay_start, pay_end,
        scheduled_courses_list, all_exams, all_shifts_list, all_fitness_logs, today,
        holiday_date_map
    )

    upcoming_exams = [e for e in all_exams if not e.is_completed and e.days_left >= 0]
    nearest_exam = upcoming_exams[0] if upcoming_exams else None

    todays_courses = [c for c in scheduled_courses_list if c.class_date == today]
    todays_exams = [e for e in all_exams if e.target_date == today and not e.is_completed]
    todays_shifts = [s for s in all_shifts_list if s.shift_date == today]

    career_items = list(CareerItem.objects.all())
    for ci in career_items:
        if ci.target_date:
            ci.days_left = (ci.target_date - today).days
        else:
            ci.days_left = None

    career_kanban_columns = [
        {'code': 'prep', 'label': '準備中・対策学習', 'items': [c for c in career_items if c.stage == 'prep']},
        {'code': 'entry', 'label': '申込・ES提出済', 'items': [c for c in career_items if c.stage == 'entry']},
        {'code': 'test', 'label': 'SPI・テスト受験', 'items': [c for c in career_items if c.stage == 'test']},
        {'code': 'interview', 'label': '面接選考中', 'items': [c for c in career_items if c.stage == 'interview']},
        {'code': 'offer', 'label': '内定・目標達成', 'items': [c for c in career_items if c.stage == 'offer']},
    ]

    todos = list(QuickTodo.objects.all())
    pending_todos_count = sum(1 for t in todos if not t.is_done)
    completed_todos_count = sum(1 for t in todos if t.is_done)
    ai_logs = list(AICommandLog.objects.exclude(user_command__startswith='[')[:15])

    current_ym = f"{today.year:04d}-{today.month:02d}"
    default_form_date = today.strftime('%Y-%m-%d') if selected_ym == current_ym else f"{selected_ym}-01"
    default_shift_date = today.strftime('%Y-%m-%d') if (pay_start <= today <= pay_end) else pay_start.strftime('%Y-%m-%d')

    context = {
        'active_tab': active_tab,
        'ai_drawer_open': ai_drawer_open,
        'today': today,
        'today_str': today.strftime('%Y-%m-%d'),
        'default_form_date': default_form_date,
        'default_shift_date': default_shift_date,
        'today_weekday_jp': today_weekday_jp,
        'sel_year': sel_year,
        'sel_month': sel_month,
        'selected_ym': selected_ym,
        'prev_ym': prev_ym,
        'next_ym': next_ym,
        'monthly_setting': monthly_setting,
        'pay_start': pay_start,
        'pay_end': pay_end,
        'pay_period_days': pay_period_days,
        'pay_period_shifts': pay_period_shifts,
        'calendar_month_shifts': calendar_month_shifts,
        'all_shifts_list': all_shifts_list,
        'monthly_wage_only': f"{monthly_wage_only:,}",
        'monthly_wage_raw': monthly_wage_only,
        'fixed_transport_fee_fmt': f"{fixed_transport_fee:,}",
        'fixed_transport_raw': fixed_transport_fee,
        'monthly_total_pay': f"{monthly_total_pay:,}",
        'monthly_total_pay_raw': monthly_total_pay,
        'estimated_withholding_tax_fmt': f"{estimated_withholding_tax:,}",
        'estimated_net_pay_fmt': f"{estimated_net_pay:,}",
        'monthly_hours': monthly_hours,
        'monthly_shift_count': monthly_shift_count,
        'cal_month_wage': f"{cal_month_wage:,}",
        'cal_month_hours': cal_month_hours,
        'weekly_hours': weekly_hours,
        'yearly_wage_pay': f"{yearly_wage_pay:,}",
        'yearly_total_pay': f"{yearly_total_pay:,}",
        'remaining_to_103_fmt': f"{remaining_to_103:,}",
        'remaining_hours_to_103': remaining_hours_to_103,
        'remaining_shifts_to_103': remaining_shifts_to_103,
        'safe_monthly_pace_to_103_fmt': f"{safe_monthly_pace_to_103:,}",
        'wall_103_percent': wall_103_percent,
        'weekly_timetables': weekly_timetables,
        'month_courses': month_courses,
        'all_courses_list': scheduled_courses_list,
        'subject_summaries': subject_summaries,
        'unassigned_exams': unassigned_exams,
        'earned_credits_from_exams': earned_credits_from_exams,
        'planned_exam_credits': planned_exam_credits,
        'credit_earned_pct': credit_earned_pct,
        'occupied_slots_json': occupied_slots_json,
        'holiday_map_json': json.dumps(holiday_date_map, ensure_ascii=False),
        'school_holidays': school_holidays,
        'saturday_unit_exams': saturday_unit_exams,
        'all_exams': all_exams,
        'upcoming_exams': upcoming_exams,
        'nearest_exam': nearest_exam,
        'cal_weeks': cal_weeks,
        'current_week_timeline': current_week_timeline,
        'heatmap_weeks': heatmap_weeks,
        'heatmap_active_days': heatmap_active_days,
        'start_of_week': start_of_week,
        'end_of_week': end_of_week,
        'monthly_unified_days': monthly_unified_days,
        'pay_cycle_unified_days': pay_cycle_unified_days,
        'todays_courses': todays_courses,
        'todays_exams': todays_exams,
        'todays_shifts': todays_shifts,
        'career_items': career_items,
        'career_kanban_columns': career_kanban_columns,
        'fitness_logs': all_fitness_logs,
        'fitness_month_count': fitness_month_count,
        'fitness_month_minutes': fitness_month_minutes,
        'fitness_avg_protein': fitness_avg_protein,
        'fitness_protein_goal_rate': fitness_protein_goal_rate,
        'todos': todos,
        'pending_todos_count': pending_todos_count,
        'completed_todos_count': completed_todos_count,
        'ai_logs': ai_logs,
    }
    cal_month_total_pay = cal_month_wage + (fixed_transport_fee if calendar_month_shifts else 0)
    context.update(get_monthly_bills_data(sel_year, sel_month, cal_month_total_pay))
    return render(request, 'planner_app/dashboard.html', context)

# ==========================================
# ⚡ ドラッグ＆ドロップ ＆ 非同期APIエンドポイント
# ==========================================
def api_move_course(request):
    if request.method == 'POST':
        try:
            body = json.loads(request.body.decode('utf-8'))
            course_id = safe_int(body.get('course_id'))
            target_date = parse_date_safe(body.get('target_date'))
            target_period = safe_int(body.get('target_period'), 1)

            course = Course.objects.filter(pk=course_id).first()
            if not course or not target_date or target_period not in (1, 2, 3):
                return JsonResponse({'ok': False, 'error': '移動先の日時が無効です。'}, status=400)

            h_name = get_holiday_name_for_date(target_date)
            if h_name:
                return JsonResponse({
                    'ok': False,
                    'error': f'{target_date.strftime("%m/%d")} は「{h_name}」のため授業を配置できません。'
                }, status=400)

            conflict = Course.objects.filter(class_date=target_date, period=target_period).exclude(pk=course.pk).first()
            if conflict:
                return JsonResponse({
                    'ok': False,
                    'error': f'{target_date.strftime("%m/%d")} {target_period}限には既に「{conflict.name}」が入っています。'
                }, status=400)

            course.class_date = target_date
            course.period = target_period
            course.save()
            return JsonResponse({
                'ok': True,
                'message': f'「{course.name}」を {target_date.strftime("%m/%d")} {target_period}限 に移動しました。'
            })
        except Exception as e:
            return JsonResponse({'ok': False, 'error': str(e)}, status=400)
    return JsonResponse({'ok': False}, status=405)


def api_update_career_stage(request):
    if request.method == 'POST':
        try:
            body = json.loads(request.body.decode('utf-8'))
            career_id = safe_int(body.get('career_id'))
            new_stage = str(body.get('stage') or '').strip()
            if new_stage not in ('prep', 'entry', 'test', 'interview', 'offer'):
                return JsonResponse({'ok': False, 'error': '無効なステージです。'}, status=400)

            item = CareerItem.objects.filter(pk=career_id).first()
            if not item:
                return JsonResponse({'ok': False, 'error': '項目が見つかりません。'}, status=404)
            item.stage = new_stage
            item.save()
            return JsonResponse({
                'ok': True,
                'stage_label': item.get_stage_display(),
                'message': f'「{item.title}」を【{item.get_stage_display()}】に移動しました。'
            })
        except Exception as e:
            return JsonResponse({'ok': False, 'error': str(e)}, status=400)
    return JsonResponse({'ok': False}, status=405)


# ==========================================
# 📥 エクスポート（CSV・iCalendar(.ics)・JSON）＆ 復元
# ==========================================
def export_payroll_csv(request):
    req_month = request.GET.get('month', '')
    sel_year, sel_month = parse_year_month(req_month)
    selected_ym = f"{sel_year:04d}-{sel_month:02d}"
    setting = get_or_init_monthly_setting(selected_ym, selected_ym)
    pay_start, pay_end = get_pay_period_dates(sel_year, sel_month, setting.pay_cycle)

    shifts = list(PartTimeShift.objects.filter(shift_date__gte=pay_start, shift_date__lte=pay_end).order_by('shift_date', 'start_time'))
    wage_total = sum(s.wage_pay for s in shifts)
    hours_total = round(sum(s.work_hours for s in shifts), 2)
    grand_total = wage_total + setting.fixed_transport_fee

    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="LifeNote_Payroll_{selected_ym}.csv"'
    response.write('\ufeff')

    writer = csv.writer(response)
    writer.writerow(['LifeNote 給与・シフト明細', f'対象期間: {pay_start.strftime("%Y/%m/%d")} 〜 {pay_end.strftime("%Y/%m/%d")}'])
    writer.writerow([])
    writer.writerow(['勤務日', '曜日', '開始時間', '終了時間', '休憩(分)', '実働時間(h)', '時給(円)', '日給(円)', '勤務先', 'メモ'])

    for s in shifts:
        writer.writerow([
            s.shift_date.strftime('%Y-%m-%d'),
            s.weekday_jp,
            s.start_time.strftime('%H:%M'),
            s.end_time.strftime('%H:%M'),
            s.break_minutes,
            s.work_hours,
            s.hourly_wage,
            s.wage_pay,
            safe_csv_cell(s.workplace),
            safe_csv_cell(s.memo),
        ])

    writer.writerow([])
    writer.writerow(['合計勤務回数', f'{len(shifts)}回', '合計実働時間', f'{hours_total}h', '基本給合計', f'¥{wage_total:,}'])
    writer.writerow(['月額固定交通費', f'¥{setting.fixed_transport_fee:,}', '', '', '総支給見込み額', f'¥{grand_total:,}'])
    return response


def export_timetable_csv(request):
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="LifeNote_Timetable_Courses.csv"'
    response.write('\ufeff')

    writer = csv.writer(response)
    writer.writerow(['【1】授業スケジュール一覧'])
    writer.writerow(['授業日', '曜日', '時限', '時間帯', '科目グループ', '表示授業名', '担当教員', '単位数', '出欠状態', '区分・内容メモ'])

    for c in Course.objects.filter(period__in=[1, 2, 3]).order_by('class_date', 'period'):
        writer.writerow([
            c.class_date.strftime('%Y-%m-%d'),
            c.weekday_jp,
            f'{c.period}限',
            c.period_time_str,
            safe_csv_cell(_strip_course_number(c.unified_name)),
            safe_csv_cell(c.name),
            safe_csv_cell(c.teacher),
            c.credits if c.has_unit_exam else 0,
            c.get_status_display(),
            safe_csv_cell(c.memo),
        ])

    writer.writerow([])
    writer.writerow(['【2】単位修得試験・レポート課題一覧'])
    writer.writerow(['実施日・締切日', '曜日', '種類', 'タイトル', '単位数', '進捗率(%)', '状態', '詳細メモ'])

    for e in ExamTask.objects.all().order_by('target_date'):
        writer.writerow([
            e.target_date.strftime('%Y-%m-%d'),
            e.weekday_jp,
            e.get_category_display(),
            safe_csv_cell(e.title),
            e.credits if e.category == 'unit_exam' else 0,
            e.progress,
            '合格・完了' if e.is_completed else '未完了',
            safe_csv_cell(e.detail),
        ])

    return response


def _ics_escape(text) -> str:
    s = str(text or '')
    s = s.replace('\\', '\\\\').replace(';', '\\;').replace(',', '\\,')
    return s.replace('\r\n', '\\n').replace('\n', '\\n').replace('\r', '\\n')


def _ics_fold(line: str) -> str:
    if len(line.encode('utf-8')) <= 75:
        return line
    chunks, cur, cur_bytes = [], '', 0
    for ch in line:
        ch_len = len(ch.encode('utf-8'))
        if cur_bytes + ch_len > 75:
            chunks.append(cur)
            cur = ' ' + ch
            cur_bytes = 1 + ch_len
        else:
            cur += ch
            cur_bytes += ch_len
    if cur:
        chunks.append(cur)
    return '\r\n'.join(chunks)


def export_ical_ics(request):
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//LifeNote//Campus and Life Workspace//JA",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:LifeNote スケジュール",
        "X-WR-TIMEZONE:Asia/Tokyo",
    ]
    now_stamp = datetime.utcnow().strftime('%Y%m%dT%H%M%SZ')

    for c in Course.objects.filter(period__in=[1, 2, 3]):
        st, et = PERIOD_START_END.get(c.period, (time(9, 30), time(11, 0)))
        dt_start = datetime.combine(c.class_date, st).strftime('%Y%m%dT%H%M%S')
        dt_end = datetime.combine(c.class_date, et).strftime('%Y%m%dT%H%M%S')
        summary = f"授業 {c.period}限: {c.name}"
        desc = f"担当: {c.teacher or '-'} / 状態: {c.get_status_display()} / {c.memo}"
        lines.extend([
            "BEGIN:VEVENT",
            f"UID:lifenote-course-{c.pk}@lifenote.local",
            f"DTSTAMP:{now_stamp}",
            f"DTSTART;TZID=Asia/Tokyo:{dt_start}",
            f"DTEND;TZID=Asia/Tokyo:{dt_end}",
            f"SUMMARY:{_ics_escape(summary)}",
            f"DESCRIPTION:{_ics_escape(desc)}",
            "END:VEVENT",
        ])

    for s in PartTimeShift.objects.all():
        start_dt, end_dt = s._get_datetimes()
        dt_start = start_dt.strftime('%Y%m%dT%H%M%S')
        dt_end = end_dt.strftime('%Y%m%dT%H%M%S')
        summary = f"バイト: {s.workplace} (¥{s.wage_pay:,})"
        desc = f"実働: {s.work_hours}h / 時給: ¥{s.hourly_wage} / {s.memo}"
        lines.extend([
            "BEGIN:VEVENT",
            f"UID:lifenote-shift-{s.pk}@lifenote.local",
            f"DTSTAMP:{now_stamp}",
            f"DTSTART;TZID=Asia/Tokyo:{dt_start}",
            f"DTEND;TZID=Asia/Tokyo:{dt_end}",
            f"SUMMARY:{_ics_escape(summary)}",
            f"DESCRIPTION:{_ics_escape(desc)}",
            "END:VEVENT",
        ])

    for e in ExamTask.objects.all():
        d_str = e.target_date.strftime('%Y%m%d')
        next_d_str = (e.target_date + timedelta(days=1)).strftime('%Y%m%d')
        summary = f"{e.get_category_display()}: {e.title}"
        desc = f"単位: {e.credits} / 進捗: {e.progress}% / {e.detail}"
        lines.extend([
            "BEGIN:VEVENT",
            f"UID:lifenote-exam-{e.pk}@lifenote.local",
            f"DTSTAMP:{now_stamp}",
            f"DTSTART;VALUE=DATE:{d_str}",
            f"DTEND;VALUE=DATE:{next_d_str}",
            f"SUMMARY:{_ics_escape(summary)}",
            f"DESCRIPTION:{_ics_escape(desc)}",
            "END:VEVENT",
        ])

    for ci in CareerItem.objects.exclude(target_date=None):
        d_str = ci.target_date.strftime('%Y%m%d')
        next_d_str = (ci.target_date + timedelta(days=1)).strftime('%Y%m%d')
        summary = f"就活締切: {ci.title} ({ci.get_stage_display()})"
        desc = f"{ci.role_or_goal} / {ci.note}"
        lines.extend([
            "BEGIN:VEVENT",
            f"UID:lifenote-career-{ci.pk}@lifenote.local",
            f"DTSTAMP:{now_stamp}",
            f"DTSTART;VALUE=DATE:{d_str}",
            f"DTEND;VALUE=DATE:{next_d_str}",
            f"SUMMARY:{_ics_escape(summary)}",
            f"DESCRIPTION:{_ics_escape(desc)}",
            "END:VEVENT",
        ])

    lines.append("END:VCALENDAR")
    ics_content = "\r\n".join(_ics_fold(ln) for ln in lines)

    response = HttpResponse(ics_content, content_type='text/calendar; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="LifeNote_Schedule.ics"'
    return response


def export_full_backup_json(request):
    backup_data = {
        'exported_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'courses': [
            {
                'class_date': c.class_date.strftime('%Y-%m-%d'),
                'period': c.period,
                'name': c.name,
                'teacher': c.teacher,
                'has_unit_exam': c.has_unit_exam,
                'credits': c.credits,
                'status': c.status,
                'color': c.color,
                'memo': c.memo,
            }
            for c in Course.objects.all()
        ],
        'exams': [
            {
                'category': e.category,
                'title': e.title,
                'credits': e.credits,
                'target_date': e.target_date.strftime('%Y-%m-%d'),
                'target_time': e.target_time.strftime('%H:%M') if e.target_time else None,
                'detail': e.detail,
                'progress': e.progress,
                'is_completed': e.is_completed,
            }
            for e in ExamTask.objects.all()
        ],
        'shifts': [
            {
                'workplace': s.workplace,
                'shift_date': s.shift_date.strftime('%Y-%m-%d'),
                'start_time': s.start_time.strftime('%H:%M'),
                'end_time': s.end_time.strftime('%H:%M'),
                'break_minutes': s.break_minutes,
                'hourly_wage': s.hourly_wage,
                'memo': s.memo,
            }
            for s in PartTimeShift.objects.all()
        ],
        'career_items': [
            {
                'item_type': ci.item_type,
                'title': ci.title,
                'role_or_goal': ci.role_or_goal,
                'stage': ci.stage,
                'start_date': ci.start_date.strftime('%Y-%m-%d') if ci.start_date else None,
                'target_date': ci.target_date.strftime('%Y-%m-%d') if ci.target_date else None,
                'note': ci.note,
            }
            for ci in CareerItem.objects.all()
        ],
        'fitness_logs': [
            {
                'log_date': fl.log_date.strftime('%Y-%m-%d'),
                'workout_type': fl.workout_type,
                'duration_min': fl.duration_min,
                'protein_g': fl.protein_g,
                'memo': fl.memo,
            }
            for fl in FitnessLog.objects.all()
        ],
        'todos': [
            {
                'task': t.task,
                'priority': t.priority,
                'is_done': t.is_done,
            }
            for t in QuickTodo.objects.all()
        ],
        'bills': [
            json.loads(log.ai_action_summary)
            for log in AICommandLog.objects.filter(user_command__startswith=BILL_PREFIX)
            if log.ai_action_summary.startswith('{')
        ],
        'holidays': [
            {
                'title': h.title,
                'holiday_type': h.holiday_type,
                'start_date': h.start_date.strftime('%Y-%m-%d'),
                'end_date': h.end_date.strftime('%Y-%m-%d'),
                'memo': h.memo,
            }
            for h in SchoolHoliday.objects.all()
        ],
        'monthly_settings': [
            {
                'target_month': ms.target_month,
                'fixed_transport_fee': ms.fixed_transport_fee,
                'default_hourly_wage': ms.default_hourly_wage,
                'pay_cycle': ms.pay_cycle,
            }
            for ms in MonthlySetting.objects.all()
        ],
    }
    response = HttpResponse(
        json.dumps(backup_data, ensure_ascii=False, indent=2),
        content_type='application/json; charset=utf-8'
    )
    response['Content-Disposition'] = f'attachment; filename="LifeNote_Backup_{timezone.localdate().strftime("%Y%m%d")}.json"'
    return response


@require_POST
def import_backup_json(request):
    if request.FILES.get('backup_file'):
        return_month = request.POST.get('return_month', '')
        return_tab = request.POST.get('return_tab', 'overview')
        try:
            raw_file = request.FILES['backup_file']
            data = json.loads(raw_file.read().decode('utf-8-sig'))
            restored = 0
            today = timezone.localdate()

            with transaction.atomic():
                for ms in data.get('monthly_settings', []):
                    tm = str(ms.get('target_month') or '').strip()
                    if tm and not MonthlySetting.objects.filter(target_month=tm).exists():
                        MonthlySetting.objects.create(
                            target_month=tm,
                            fixed_transport_fee=safe_int(ms.get('fixed_transport_fee'), 0),
                            default_hourly_wage=safe_int(ms.get('default_hourly_wage'), 1626),
                            pay_cycle=str(ms.get('pay_cycle') or 'cur21_next20'),
                        )
                        restored += 1

                for h in data.get('holidays', []):
                    title = str(h.get('title') or '').strip()
                    s_date = parse_date_safe(h.get('start_date'), None)
                    e_date = parse_date_safe(h.get('end_date'), s_date)
                    if title and s_date and not SchoolHoliday.objects.filter(title=title, start_date=s_date).exists():
                        SchoolHoliday.objects.create(
                            title=title,
                            holiday_type=str(h.get('holiday_type') or 'school_off'),
                            start_date=s_date,
                            end_date=e_date,
                            memo=str(h.get('memo') or ''),
                        )
                        restored += 1

                for c in data.get('courses', []):
                    d_obj = parse_date_safe(c.get('class_date'), today)
                    per = safe_int(c.get('period'), 1)
                    name = str(c.get('name') or '').strip()
                    if name and not Course.objects.filter(class_date=d_obj, period=per, name=name).exists():
                        Course.objects.create(
                            class_date=d_obj,
                            period=per,
                            name=name,
                            teacher=str(c.get('teacher') or ''),
                            has_unit_exam=parse_bool(c.get('has_unit_exam', True), True),
                            credits=safe_int(c.get('credits'), 2),
                            status=str(c.get('status') or 'scheduled'),
                            color=str(c.get('color') or '#dbeafe'),
                            memo=str(c.get('memo') or ''),
                        )
                        restored += 1

                for e in data.get('exams', []):
                    title = str(e.get('title') or '').strip()
                    t_date = parse_date_safe(e.get('target_date'), today)
                    t_time = parse_time_safe(e.get('target_time'), None)
                    if title and not ExamTask.objects.filter(title=title, target_date=t_date, target_time=t_time).exists():
                        ExamTask.objects.create(
                            category=str(e.get('category') or 'unit_exam'),
                            title=title,
                            credits=safe_int(e.get('credits'), 2),
                            target_date=t_date,
                            target_time=t_time,
                            detail=str(e.get('detail') or ''),
                            progress=safe_int(e.get('progress'), 0),
                            is_completed=parse_bool(e.get('is_completed', False), False),
                        )
                        restored += 1

                for s in data.get('shifts', []):
                    s_date = parse_date_safe(s.get('shift_date'), today)
                    st = parse_time_safe(s.get('start_time'), time(17, 0))
                    et = parse_time_safe(s.get('end_time'), time(22, 0))
                    wp = str(s.get('workplace') or 'アルバイト')
                    if not PartTimeShift.objects.filter(shift_date=s_date, start_time=st, end_time=et, workplace=wp).exists():
                        PartTimeShift.objects.create(
                            workplace=wp,
                            shift_date=s_date,
                            start_time=st,
                            end_time=et,
                            break_minutes=safe_int(s.get('break_minutes'), 0),
                            hourly_wage=safe_int(s.get('hourly_wage'), 1626),
                            memo=str(s.get('memo') or ''),
                        )
                        restored += 1

                for ci in data.get('career_items', []):
                    title = str(ci.get('title') or '').strip()
                    if title and not CareerItem.objects.filter(title=title).exists():
                        CareerItem.objects.create(
                            item_type=str(ci.get('item_type') or 'job'),
                            title=title,
                            role_or_goal=str(ci.get('role_or_goal') or ''),
                            stage=str(ci.get('stage') or 'prep'),
                            start_date=parse_date_safe(ci.get('start_date'), None),
                            target_date=parse_date_safe(ci.get('target_date'), None),
                            note=str(ci.get('note') or ''),
                        )
                        restored += 1

                for fl in data.get('fitness_logs', []):
                    l_date = parse_date_safe(fl.get('log_date'), today)
                    w_type = str(fl.get('workout_type') or 'strength_cardio')
                    dur = safe_int(fl.get('duration_min'), 60)
                    prot = safe_int(fl.get('protein_g'), 130)
                    memo_str = str(fl.get('memo') or '')
                    if not FitnessLog.objects.filter(log_date=l_date, workout_type=w_type, duration_min=dur, protein_g=prot, memo=memo_str).exists():
                        FitnessLog.objects.create(
                            log_date=l_date,
                            workout_type=w_type,
                            duration_min=dur,
                            protein_g=prot,
                            memo=memo_str,
                        )
                        restored += 1

                for td in data.get('todos', []):
                    task = str(td.get('task') or '').strip()
                    if task and not QuickTodo.objects.filter(task=task).exists():
                        QuickTodo.objects.create(
                            task=task,
                            priority=str(td.get('priority') or 'mid'),
                            is_done=parse_bool(td.get('is_done', False), False),
                        )
                        restored += 1

                for bl in data.get('bills', []):
                    if isinstance(bl, dict) and bl.get('title'):
                        b_date_str = str(bl.get('bill_date') or '')[:10]
                        cmd_key = f"{BILL_PREFIX} {b_date_str} {bl.get('title')}"[:250]
                        if not AICommandLog.objects.filter(user_command=cmd_key).exists():
                            AICommandLog.objects.create(
                                user_command=cmd_key,
                                ai_action_summary=json.dumps(bl, ensure_ascii=False),
                            )
                            restored += 1

            messages.success(request, f"バックアップから {restored} 件のデータを復元・統合しました。")
        except Exception as e:
            messages.error(request, f"バックアップファイルの読み込みに失敗しました（{e}）。")
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


# ==========================================
# 月額固定交通費・標準時給・給与サイクル・科目マスター設定
# ==========================================
def save_monthly_setting(request):
    if request.method == 'POST':
        target_month = request.POST.get('target_month', '').strip()
        return_tab = request.POST.get('return_tab', 'payroll')
        fixed_transport_fee = safe_int(request.POST.get('fixed_transport_fee'), 0)
        default_hourly_wage = safe_int(request.POST.get('default_hourly_wage'), 1626)
        pay_cycle = request.POST.get('pay_cycle', 'cur21_next20')
        if pay_cycle not in ('cur21_next20', 'prev21_cur20'):
            pay_cycle = 'cur21_next20'

        if target_month:
            setting = get_or_init_monthly_setting(target_month, target_month)
            setting.fixed_transport_fee = fixed_transport_fee
            setting.default_hourly_wage = default_hourly_wage
            setting.pay_cycle = pay_cycle
            setting.save()
            messages.success(request, f"{target_month} の給与設定（固定交通費: ¥{fixed_transport_fee:,} / 時給: ¥{default_hourly_wage:,}）を保存しました。")
        return redirect_with_state(target_month, return_tab)
    return redirect('dashboard')


def save_subject_master(request):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '').strip()
        return_tab = request.POST.get('return_tab', 'timetable')
        old_unified_name = request.POST.get('old_unified_name', '').strip()
        raw_name = request.POST.get('name', '').strip() or request.POST.get('unified_name', '').strip()
        teacher = request.POST.get('teacher', '').strip()
        has_unit_exam = (request.POST.get('has_unit_exam', 'yes') == 'yes')
        credits = safe_int(request.POST.get('credits'), 2) if has_unit_exam else 0
        raw_color = request.POST.get('color', 'auto').strip() or 'auto'
        color = pick_unique_subject_color(raw_name, raw_color, fallback_name=old_unified_name)
        exam_date_str = request.POST.get('exam_date', '').strip()

        clean_name = _strip_course_number(normalize_subject_name(raw_name))
        if not clean_name:
            messages.error(request, "科目名を入力してください。")
            return redirect_with_state(return_month, return_tab)

        old_clean = _strip_course_number(normalize_subject_name(old_unified_name)) if old_unified_name else clean_name

        matched_courses = [
            c for c in Course.objects.all()
            if is_same_subject_group(c.unified_name, old_clean) or is_same_subject_group(c.unified_name, clean_name)
        ]
        if matched_courses:
            sync_unified_subject_settings(
                old_clean, has_unit_exam, credits,
                new_base_name=clean_name, teacher=teacher if teacher else None, color=color
            )
        else:
            Course.objects.create(
                class_date=date.today(),
                period=0,
                name=clean_name,
                teacher=teacher,
                has_unit_exam=has_unit_exam,
                credits=credits,
                status='scheduled',
                color=color,
            )

        if has_unit_exam and exam_date_str:
            parsed_ed = parse_date_safe(exam_date_str)
            if parsed_ed:
                existing_ue = next(
                    (e for e in ExamTask.objects.filter(category='unit_exam') if is_same_subject_group(e.unified_subject_name, clean_name)),
                    None
                )
                if existing_ue:
                    existing_ue.title = f"{clean_name} 単位修得試験"
                    existing_ue.credits = credits
                    existing_ue.target_date = parsed_ed
                    existing_ue.save()
                else:
                    ExamTask.objects.create(
                        category='unit_exam',
                        title=f"{clean_name} 単位修得試験",
                        credits=credits,
                        target_date=parsed_ed,
                    )
        elif not has_unit_exam:
            for e in ExamTask.objects.filter(category='unit_exam'):
                if is_same_subject_group(e.unified_subject_name, clean_name):
                    e.delete()

        auto_clean_and_merge_duplicates()
        messages.success(
            request,
            f"科目「{clean_name}」[{ '単位修得試験あり ' + str(credits) + '単位' if has_unit_exam else '試験なし 0単位' }] を保存しました。"
        )
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


def delete_subject_master(request):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '').strip()
        return_tab = request.POST.get('return_tab', 'timetable')
        unified_name = _strip_course_number(normalize_subject_name(request.POST.get('unified_name', '')))

        if unified_name:
            del_c = 0
            for c in Course.objects.all():
                if is_same_subject_group(c.unified_name, unified_name):
                    c.delete()
                    del_c += 1
            for e in ExamTask.objects.all():
                if is_same_subject_group(e.unified_subject_name, unified_name):
                    e.delete()
            messages.info(request, f"科目「{unified_name}」（関連授業 {del_c} コマ・試験・課題含む）を削除しました。")
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


# ==========================================
# ✨ AIサポート 通信エンジン
# ==========================================
def build_gemini_endpoint_url(endpoint_path, api_key=None):
    return f"https://generativelanguage.googleapis.com/v1beta/{endpoint_path}"


def sanitize_api_key(raw_key):
    return re.sub(r'[^A-Za-z0-9_\-\.]', '', str(raw_key or '').strip())


def build_app_state_snapshot(sel_year, sel_month, setting):
    today = date.today()
    p_start, p_end = get_pay_period_dates(sel_year, sel_month, setting.pay_cycle)

    subjects_info = []
    seen_u = set()
    for c in Course.objects.all():
        u = _strip_course_number(c.unified_name)
        if u and u not in seen_u:
            seen_u.add(u)
            subjects_info.append(f"{u}({'試験あり:' + str(c.credits) + '単位' if c.has_unit_exam else '試験なし:0単位'})")

    courses_info = [
        f"{c.class_date.strftime('%Y-%m-%d')}({c.weekday_jp}){c.period}限:{c.name}[{c.get_status_display()}]"
        for c in Course.objects.filter(period__in=[1, 2, 3], class_date__year=sel_year, class_date__month=sel_month)
    ]

    p_shifts = list(PartTimeShift.objects.filter(shift_date__gte=p_start, shift_date__lte=p_end))
    wage_sum = sum(s.wage_pay for s in p_shifts)
    hours_sum = round(sum(s.work_hours for s in p_shifts), 1)
    total_pay = wage_sum + setting.fixed_transport_fee
    shifts_info = [
        f"{s.shift_date.strftime('%Y-%m-%d')}({s.weekday_jp}){s.start_time.strftime('%H:%M')}-{s.end_time.strftime('%H:%M')}(¥{s.wage_pay})"
        for s in p_shifts
    ]

    exams_info = [
        f"{e.target_date.strftime('%Y-%m-%d')} {e.get_category_display()}:{e.title}({'合格/完了' if e.is_completed else '進捗' + str(e.progress) + '%'})"
        for e in ExamTask.objects.all()[:15]
    ]
    todos_info = [f"{t.task}({'完了' if t.is_done else '未完了'})" for t in QuickTodo.objects.all()[:15]]
    career_info = [f"[{c.get_item_type_display()}]{c.title}({c.get_stage_display()})" for c in CareerItem.objects.all()[:10]]

    upcoming_calendar = [
        f"{(today + timedelta(days=i)).strftime('%Y-%m-%d')}({WEEKDAY_JP[(today + timedelta(days=i)).weekday()]})"
        for i in range(-2, 21)
    ]

    return f"""
【現在日時・カレンダー情報】
- 今日の日付: {today.strftime('%Y-%m-%d')} ({WEEKDAY_JP[today.weekday()]}曜日)
- 画面で選択中の年月: {sel_year}年{sel_month}月
- 直近の日付と曜日の対応表: {', '.join(upcoming_calendar)}

【現在のアプリ内データベース状態】
1. 履修科目一覧: {', '.join(subjects_info) if subjects_info else 'なし'}
2. {sel_month}月の登録済み授業コマ(1限1科目制限): {', '.join(courses_info) if courses_info else 'なし'}
3. アルバイト給与状況(期間: {p_start.strftime('%Y-%m-%d')} 〜 {p_end.strftime('%Y-%m-%d')}):
   - 標準時給: {setting.default_hourly_wage}円 / 月額固定交通費: {setting.fixed_transport_fee}円
   - 期間内のシフト回数: {len(p_shifts)}回 ({hours_sum}時間)
   - 基本給合計: {wage_sum}円 + 固定交通費: {setting.fixed_transport_fee}円 = 現在の総支給見込み: {total_pay}円
   - 登録シフト内訳: {', '.join(shifts_info) if shifts_info else 'なし'}
4. 試験・単位修得試験・レポート課題: {', '.join(exams_info) if exams_info else 'なし'}
5. ToDoリスト: {', '.join(todos_info) if todos_info else 'なし'}
6. 就活・SPI・キャリア: {', '.join(career_info) if career_info else 'なし'}
"""


def get_available_gemini_models(api_key, ssl_ctx):
    priority_models = [
        "gemini-2.5-flash",
        "gemini-2.0-flash",
        "gemini-flash-latest",
    ]

    list_url = build_gemini_endpoint_url("models", api_key)
    req = urllib.request.Request(
        list_url,
        headers={"x-goog-api-key": api_key},
        method="GET"
    )
    try:
        with urllib.request.urlopen(req, timeout=10, context=ssl_ctx) as res:
            data = json.loads(res.read().decode('utf-8'))
            models = data.get('models', [])
    except Exception:
        return priority_models

    exclude_keywords = (
        'embedding', 'imagen', 'veo', 'tts', 'audio', 'vision',
        'aqa', 'bisheng', 'robotics', 'computer-use', 'thinking', 'learnlm',
    )

    discovered = []
    for m in models:
        methods = m.get('supportedGenerationMethods', [])
        if 'generateContent' not in methods:
            continue
        short_name = m.get('name', '').replace('models/', '')
        if not short_name.startswith('gemini'):
            continue
        if any(ex in short_name.lower() for ex in exclude_keywords):
            continue
        discovered.append(short_name)

    final_list = list(priority_models)
    for dm in discovered:
        if dm not in final_list:
            final_list.append(dm)

    return final_list[:5]


def call_real_gemini_agent(api_key, user_prompt, sel_year, sel_month, setting):
    clean_key = sanitize_api_key(api_key)
    if not clean_key:
        return None, "APIキーが空です"

    app_snapshot = build_app_state_snapshot(sel_year, sel_month, setting)

    system_instruction = f"""
あなたは学生向け統合管理アプリ「LifeNote」に搭載された「AIサポート」です。
ユーザーの質問に対する具体的な計算・アドバイス・回答を行うと同時に、データベースを直接操作する `actions` 配列を生成してください。

{app_snapshot}

【重要なアプリ仕様】
- 授業は1日3限まで（1限=09:30-11:00, 2限=11:10-12:40, 3限=13:40-15:10）。1限につき1科目しか登録できません。また祝日や休校日・長期休みには授業を登録できません。
- レポートあり科目は「①担任へ提出(progress=30) → ②大学へ提出(progress=70) → ③レポート合格(progress=100)」＋単位修得試験は「①試験内容3つを担任へ提出(progress=40) → ②3つの内1つを本番受験(progress=70) → ③合格(progress=100)」で単位が取得できます。レポートなし科目は単位修得試験の合格のみで単位取得。ES・答案作成・SPI対策は試験なし0単位です。
- アルバイト給料は「21日〜翌月20日」の期間で集計され、月額固定交通費が月1回加算されます（22時以降は深夜割増1.25倍）。
- ユーザーが「シフト削除」「授業削除」と指示した場合は、必ず `delete_shift` や `delete_course` を選び、絶対に新規追加しないでください。

【出力フォーマット（必ず以下のJSON形式のみを出力してください）】
{{
  "reply": "ユーザーへの丁寧で具体的な回答・計算結果・実行した操作の報告",
  "target_tab": "overview" | "timetable" | "monthly_list" | "payroll" | "bills" | "calendar" | "tasks" | "career" | "fitness",
  "actions": [
    {{
      "type": "add_course" | "delete_course" | "update_attendance" | "save_subject" | "delete_subject" | "add_shift" | "delete_shift" | "update_setting" | "add_exam" | "complete_exam" | "add_career" | "add_fitness" | "add_todo" | "complete_todo" | "organize",
      "name": "科目名（丸数字・番号付き可）・タイトル・タスク名・企業名",
      "dates": ["YYYY-MM-DD"],
      "period": 1,
      "has_unit_exam": true,
      "credits": 2,
      "teacher": "",
      "status": "scheduled" | "attended" | "absent",
      "start_time": "17:00",
      "end_time": "22:00",
      "break_minutes": 0,
      "hourly_wage": {setting.default_hourly_wage},
      "fixed_transport_fee": {setting.fixed_transport_fee},
      "exam_category": "unit_exam" | "exam" | "assignment" | "cert",
      "career_type": "spi" | "job" | "es_interview" | "event" | "cert",
      "role_or_goal": "",
      "start_date": "YYYY-MM-DD",
      "target_date": "YYYY-MM-DD",
      "workout_type": "strength_cardio" | "strength" | "cardio" | "stretch" | "rest",
      "duration_min": 60,
      "protein_g": 130,
      "priority": "high" | "mid" | "low",
      "memo": ""
    }}
  ]
}}
"""

    ssl_ctx = ssl._create_unverified_context()
    models_to_try = get_available_gemini_models(clean_key, ssl_ctx)
    errors_log = []

    for model_name in models_to_try:
        url = build_gemini_endpoint_url(f"models/{model_name}:generateContent", clean_key)

        payload = {
            "contents": [
                {"parts": [{"text": system_instruction + "\n\n【ユーザーの指示・質問】\n" + user_prompt}]}
            ],
            "generationConfig": {
                "temperature": 0.2,
                "responseMimeType": "application/json"
            }
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode('utf-8'),
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": clean_key,
            },
            method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=20, context=ssl_ctx) as res:
                res_body = res.read().decode('utf-8')
                res_data = json.loads(res_body)
                parts = res_data.get('candidates', [{}])[0].get('content', {}).get('parts', [])
                raw_text = "".join(p.get('text', '') for p in parts).strip()

                json_match = re.search(r'\{[\s\S]*\}', raw_text)
                if json_match:
                    parsed_json = json.loads(json_match.group(0))
                    parsed_json['_model_used'] = model_name
                    return parsed_json, None
                else:
                    errors_log.append(f"{model_name}: JSON抽出失敗")
        except urllib.error.HTTPError as e:
            err_body = e.read().decode('utf-8', errors='ignore')
            try:
                err_msg = json.loads(err_body).get('error', {}).get('message', err_body[:120])
            except Exception:
                err_msg = err_body[:120]
            errors_log.append(f"{model_name} (HTTP {e.code}): {err_msg}")
            if e.code in (400, 401, 403) and ("API_KEY" in err_body.upper() or "KEY_INVALID" in err_body.upper()):
                break
        except Exception as e:
            errors_log.append(f"{model_name}: {str(e)}")

    return None, " / ".join(errors_log[:2])


def execute_gemini_actions(actions_list, sel_year, sel_month, setting):
    executed_count = 0
    today = timezone.localdate()

    for act in actions_list:
        if not isinstance(act, dict):
            continue
        atype = act.get('type', '')
        raw_name = str(act.get('name') or '').strip()
        u_name = _strip_course_number(normalize_subject_name(raw_name))
        d_strs = act.get('dates') or []
        if act.get('target_date') and not d_strs:
            d_strs = [act.get('target_date')]
        d_objs = [parse_date_safe(d) for d in d_strs if parse_date_safe(d)]

        if atype == 'save_subject' and u_name:
            has_ex = parse_bool(act.get('has_unit_exam', True), True)
            cred = safe_int(act.get('credits'), 2) if has_ex else 0
            teacher = str(act.get('teacher') or '').strip()
            color = pick_unique_subject_color(u_name, 'auto')
            existing = [c for c in Course.objects.all() if is_same_subject_group(c.unified_name, u_name)]
            if existing:
                sync_unified_subject_settings(u_name, has_ex, cred, new_base_name=u_name, teacher=teacher or None, color=color)
            else:
                Course.objects.create(
                    class_date=today, period=0, name=u_name,
                    teacher=teacher, has_unit_exam=has_ex, credits=cred, color=color
                )
            executed_count += 1

        elif atype == 'delete_subject' and u_name:
            for c in Course.objects.all():
                if is_same_subject_group(c.unified_name, u_name):
                    c.delete()
            for e in ExamTask.objects.all():
                if is_same_subject_group(e.unified_subject_name, u_name):
                    e.delete()
            executed_count += 1

        elif atype == 'add_course' and raw_name:
            per = safe_int(act.get('period'), 1)
            if per not in (1, 2, 3):
                per = 1
            has_ex = parse_bool(act.get('has_unit_exam', True), True)
            cred = safe_int(act.get('credits'), 2) if has_ex else 0
            st = act.get('status') if act.get('status') in ('scheduled', 'attended', 'absent') else 'scheduled'
            existing_subj = next((c for c in Course.objects.all() if is_same_subject_group(c.unified_name, u_name)), None)
            color = pick_unique_subject_color(u_name, 'auto')

            for d_obj in (d_objs or [today]):
                if get_holiday_name_for_date(d_obj):
                    continue
                if not Course.objects.filter(class_date=d_obj, period=per).exists():
                    Course.objects.create(
                        class_date=d_obj,
                        period=per,
                        name=raw_name,
                        teacher=str(act.get('teacher') or (existing_subj.teacher if existing_subj else '')),
                        has_unit_exam=has_ex,
                        credits=cred,
                        status=st,
                        color=color,
                        memo=str(act.get('memo') or ''),
                    )
                    executed_count += 1
            sync_unified_subject_settings(u_name, has_ex, cred, color=color)

        elif atype == 'delete_course':
            per = safe_int(act.get('period'), 0)
            if d_objs:
                for d_obj in d_objs:
                    q = Course.objects.filter(class_date=d_obj, period__in=[1, 2, 3])
                    if per in (1, 2, 3):
                        q = q.filter(period=per)
                    cnt, _ = q.delete()
                    executed_count += cnt

        elif atype == 'update_attendance':
            if not d_objs and not u_name:
                continue
            st = act.get('status') if act.get('status') in ('scheduled', 'attended', 'absent') else 'attended'
            per = safe_int(act.get('period'), 0)
            for c in Course.objects.filter(period__in=[1, 2, 3]):
                match_d = (not d_objs) or (c.class_date in d_objs)
                match_p = (per not in (1, 2, 3)) or (c.period == per)
                match_n = (not u_name) or is_same_subject_group(c.unified_name, u_name)
                if match_d and match_p and match_n:
                    c.status = st
                    c.save()
                    executed_count += 1

        elif atype == 'add_shift':
            st_time = parse_time_safe(act.get('start_time'), time(17, 0))
            et_time = parse_time_safe(act.get('end_time'), time(22, 0))
            brk = safe_int(act.get('break_minutes'), 0)
            wage = safe_int(act.get('hourly_wage'), setting.default_hourly_wage)
            wp = str(act.get('name') or 'アルバイト').strip()
            if wp in ('バイト', 'シフト', ''):
                wp = 'アルバイト'
            memo = str(act.get('memo') or '').strip()

            for d_obj in (d_objs or [today]):
                PartTimeShift.objects.create(
                    workplace=wp,
                    shift_date=d_obj,
                    start_time=st_time,
                    end_time=et_time,
                    break_minutes=brk,
                    hourly_wage=wage,
                    memo=memo,
                )
                executed_count += 1

        elif atype == 'delete_shift':
            if d_objs:
                for d_obj in d_objs:
                    cnt, _ = PartTimeShift.objects.filter(shift_date=d_obj).delete()
                    executed_count += cnt

        elif atype == 'update_setting':
            if act.get('fixed_transport_fee') is not None:
                setting.fixed_transport_fee = safe_int(act.get('fixed_transport_fee'), setting.fixed_transport_fee)
            if act.get('hourly_wage') is not None:
                setting.default_hourly_wage = safe_int(act.get('hourly_wage'), setting.default_hourly_wage)
            setting.save()
            executed_count += 1

        elif atype in ('add_exam', 'complete_exam') and raw_name:
            cat = act.get('exam_category') if act.get('exam_category') in ('unit_exam', 'exam', 'assignment', 'cert') else 'unit_exam'
            cred = safe_int(act.get('credits'), 2) if cat == 'unit_exam' else 0
            is_comp = (atype == 'complete_exam')
            t_date = d_objs[0] if d_objs else (parse_date_safe(act.get('target_date')) or today)
            t_time = parse_time_safe(act.get('start_time'), None)

            if is_comp and cat == 'unit_exam':
                if has_unpassed_reports(u_name):
                    continue
                updated = 0
                for e in ExamTask.objects.filter(category='unit_exam'):
                    if is_same_subject_group(e.unified_subject_name, u_name):
                        e.is_completed = True
                        e.progress = 100
                        e.credits = cred
                        e.save()
                        updated += 1
                if updated == 0:
                    ExamTask.objects.create(
                        category='unit_exam',
                        title=f"{u_name} 単位修得試験",
                        credits=cred,
                        target_date=t_date,
                        progress=100,
                        is_completed=True,
                    )
                sync_unified_subject_settings(u_name, True, cred)
            else:
                title_str = f"{u_name} 単位修得試験" if (cat == 'unit_exam' and '試験' not in raw_name) else raw_name
                ExamTask.objects.create(
                    category=cat,
                    title=title_str,
                    credits=cred,
                    target_date=t_date,
                    target_time=t_time,
                    detail=str(act.get('memo') or ''),
                    progress=100 if is_comp else 0,
                    is_completed=is_comp,
                )
                if cat == 'unit_exam':
                    sync_unified_subject_settings(u_name, True, cred)
            executed_count += 1

        elif atype == 'add_career' and raw_name:
            ctype = act.get('career_type') if act.get('career_type') in ('spi', 'job', 'es_interview', 'event', 'cert') else 'spi'
            s_date = parse_date_safe(act.get('start_date'), None)
            t_date = parse_date_safe(act.get('target_date'), d_objs[0] if d_objs else None)
            CareerItem.objects.create(
                item_type=ctype,
                title=raw_name,
                role_or_goal=str(act.get('role_or_goal') or ''),
                stage='prep',
                start_date=s_date,
                target_date=t_date,
                note=str(act.get('memo') or ''),
            )
            executed_count += 1

        elif atype == 'add_fitness':
            w_type = act.get('workout_type') if act.get('workout_type') in ('strength_cardio', 'strength', 'cardio', 'stretch', 'rest') else 'strength_cardio'
            dur = safe_int(act.get('duration_min'), 60)
            prot = safe_int(act.get('protein_g'), 130)
            log_d = d_objs[0] if d_objs else today
            FitnessLog.objects.create(
                log_date=log_d,
                workout_type=w_type,
                duration_min=dur,
                protein_g=prot,
                memo=str(act.get('memo') or raw_name),
            )
            executed_count += 1

        elif atype == 'add_todo' and raw_name:
            prio = act.get('priority') if act.get('priority') in ('high', 'mid', 'low') else 'mid'
            QuickTodo.objects.create(task=raw_name, priority=prio)
            executed_count += 1

        elif atype == 'complete_todo' and raw_name:
            for t in QuickTodo.objects.filter(is_done=False):
                if raw_name in t.task or t.task in raw_name:
                    t.is_done = True
                    t.save()
                    executed_count += 1

        elif atype == 'organize':
            auto_clean_and_merge_duplicates()
            executed_count += 1

    return executed_count

def ai_auto_organize(request):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '').strip()
        return_tab = request.POST.get('return_tab', 'overview')
        sel_year, sel_month = parse_year_month(return_month)

        cleaned = auto_clean_and_merge_duplicates()

        all_courses = [c for c in Course.objects.all() if c.period in (1, 2, 3)]
        month_c = [c for c in all_courses if c.class_date.year == sel_year and c.class_date.month == sel_month]
        subjects = set(_strip_course_number(c.unified_name) for c in Course.objects.all() if c.unified_name)
        unit_exams = list(ExamTask.objects.filter(category='unit_exam'))
        earned_c = sum(e.credits for e in unit_exams if e.is_completed)

        setting = get_or_init_monthly_setting(f"{sel_year:04d}-{sel_month:02d}", f"{sel_year:04d}-{sel_month:02d}")
        p_start, p_end = get_pay_period_dates(sel_year, sel_month, setting.pay_cycle)
        p_shifts = PartTimeShift.objects.filter(shift_date__gte=p_start, shift_date__lte=p_end)
        total_pay = sum(s.wage_pay for s in p_shifts) + setting.fixed_transport_fee

        summary_msg = (
            f"AIサポート整理完了（重複修復：{cleaned}件）｜"
            f"履修：{len(subjects)}科目（修得済 {earned_c}単位）｜"
            f"{sel_month}月の授業：{len(month_c)}コマ｜"
            f"給与期間（{p_start.strftime('%m/%d')}〜{p_end.strftime('%m/%d')}）見込み：¥{total_pay:,}"
        )
        AICommandLog.objects.create(
            user_command="アプリ全体の重複統合・データ整理",
            ai_action_summary=summary_msg
        )
        messages.success(request, summary_msg)
        return redirect_with_state(return_month, return_tab, cmd_open=True)
    return redirect('dashboard')


def save_ai_api_key(request):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '').strip()
        return_tab = request.POST.get('return_tab', 'overview')
        api_key = sanitize_api_key(request.POST.get('gemini_api_key', ''))
        MonthlySetting.objects.all().update(gemini_api_key=api_key)
        if api_key:
            messages.success(request, "AIサポートのAPIキーを保存しました。")
        else:
            messages.info(request, "APIキーをクリアしました。")
        return redirect_with_state(return_month, return_tab, cmd_open=True)
    return redirect('dashboard')


def extract_dates_from_text(text, default_year, default_month):
    today = date.today()
    dates = []

    if '今日' in text or '本日' in text:
        dates.append(today)
    if '明日' in text:
        dates.append(today + timedelta(days=1))
    if '明後日' in text:
        dates.append(today + timedelta(days=2))

    weekday_map = {'月': 0, '火': 1, '水': 2, '木': 3, '金': 4, '土': 5, '日': 6}
    for w_char, w_idx in weekday_map.items():
        if f"今週{w_char}" in text or f"次の{w_char}曜" in text:
            days_ahead = (w_idx - today.weekday()) % 7
            d = today + timedelta(days=days_ahead)
            if d not in dates:
                dates.append(d)
        elif f"来週{w_char}" in text:
            days_ahead = (w_idx - today.weekday()) % 7 + 7
            d = today + timedelta(days=days_ahead)
            if d not in dates:
                dates.append(d)

    for m in re.finditer(r'(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?', text):
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if d not in dates:
                dates.append(d)
        except ValueError:
            pass

    if not dates:
        m_month = re.search(r'(\d{1,2})\s*[月/]\s*(\d{1,2})\s*日?(?:\s*[、,・と]\s*\d{1,2}\s*日?)*', text)
        if m_month:
            cur_m = int(m_month.group(1))
            full_match = m_month.group(0)
            after_month = re.split(r'[月/]', full_match, maxsplit=1)[1]
            for d_str in re.findall(r'\d{1,2}', after_month):
                try:
                    d = date(default_year, cur_m, int(d_str))
                    if d not in dates:
                        dates.append(d)
                except ValueError:
                    pass
        else:
            for m_day in re.finditer(r'(\d{1,2})\s*日', text):
                try:
                    d = date(default_year, default_month, int(m_day.group(1)))
                    if d not in dates:
                        dates.append(d)
                except ValueError:
                    pass

    return dates


def ai_execute_command(request):
    if request.method != 'POST':
        return redirect('dashboard')

    return_month = request.POST.get('return_month', '').strip()
    return_tab = request.POST.get('return_tab', 'overview').strip()
    raw_cmd = request.POST.get('ai_command', '').strip()

    if not raw_cmd:
        return redirect_with_state(return_month, return_tab, cmd_open=True)

    sel_year, sel_month = parse_year_month(return_month)
    setting = get_or_init_monthly_setting(f"{sel_year:04d}-{sel_month:02d}", f"{sel_year:04d}-{sel_month:02d}")

    if setting.gemini_api_key.strip():
        llm_res, api_err = call_real_gemini_agent(
            setting.gemini_api_key.strip(), raw_cmd, sel_year, sel_month, setting
        )
        if llm_res and isinstance(llm_res, dict):
            actions = llm_res.get('actions') or []
            exec_cnt = execute_gemini_actions(actions, sel_year, sel_month, setting)
            reply_text = llm_res.get('reply') or f"{exec_cnt}件の操作を実行しました。"
            target_tab = llm_res.get('target_tab') or return_tab
            if target_tab not in ('overview', 'timetable', 'monthly_list', 'payroll', 'bills', 'calendar', 'tasks', 'career', 'fitness'):
                target_tab = return_tab

            final_summary = f"AIサポート: {reply_text}"
            AICommandLog.objects.create(
                user_command=raw_cmd[:300],
                ai_action_summary=final_summary[:500]
            )
            messages.success(request, final_summary)
            return redirect_with_state(return_month, target_tab, cmd_open=True)
        else:
            messages.warning(request, f"通信エラー（{api_err}）。内蔵AIサポートで処理を続行しました。")

    cmd = unicodedata.normalize('NFKC', raw_cmd).strip()
    target_dates = extract_dates_from_text(cmd, sel_year, sel_month)
    action_summary = ""

    if any(k in cmd for k in ['まとめ', '整理', '統合', '重複', '状況', 'レポート', '集計', '診断', 'レビュー']):
        cleaned = auto_clean_and_merge_duplicates()
        p_start, p_end = get_pay_period_dates(sel_year, sel_month, setting.pay_cycle)
        p_shifts = PartTimeShift.objects.filter(shift_date__gte=p_start, shift_date__lte=p_end)
        total_pay = sum(s.wage_pay for s in p_shifts) + setting.fixed_transport_fee
        total_hours = round(sum(s.work_hours for s in p_shifts), 1)
        subjects = set(_strip_course_number(c.unified_name) for c in Course.objects.all() if c.unified_name)
        earned_c = sum(e.credits for e in ExamTask.objects.filter(category='unit_exam', is_completed=True))
        action_summary = (
            f"AIサポート集計（重複解消：{cleaned}件）｜"
            f"履修：{len(subjects)}科目（修得済 {earned_c}単位）｜"
            f"バイト（{p_start.strftime('%m/%d')}〜{p_end.strftime('%m/%d')}）：{p_shifts.count()}回（{total_hours}h）・見込み総支給 ¥{total_pay:,}"
        )
    elif '交通費' in cmd or ('時給' in cmd and 'バイト' not in cmd and 'シフト' not in cmd):
        nums = [int(n) for n in re.findall(r'(\d+)\s*円?', cmd) if int(n) >= 100]
        if '交通費' in cmd and nums:
            setting.fixed_transport_fee = nums[0]
            setting.save()
            action_summary = f"月額固定交通費を ¥{nums[0]:,} に設定しました。"
            return_tab = 'payroll'
        elif '時給' in cmd and nums:
            setting.default_hourly_wage = nums[0]
            setting.save()
            action_summary = f"標準時給を ¥{nums[0]:,} に設定しました。"
            return_tab = 'payroll'
    elif any(k in cmd for k in ['バイト', 'シフト', '勤務']):
        return_tab = 'payroll'
        if any(k in cmd for k in ['削除', '消', 'キャンセル', '取り消', 'なくし']):
            if '全' in cmd or 'すべて' in cmd:
                p_start, p_end = get_pay_period_dates(sel_year, sel_month, setting.pay_cycle)
                cnt, _ = PartTimeShift.objects.filter(shift_date__gte=p_start, shift_date__lte=p_end).delete()
                action_summary = f"当期（{p_start.strftime('%m/%d')}〜{p_end.strftime('%m/%d')}）のシフトを全 {cnt} 件削除しました。"
            elif target_dates:
                deleted = 0
                for d in target_dates:
                    cnt, _ = PartTimeShift.objects.filter(shift_date=d).delete()
                    deleted += cnt
                action_summary = f"指定日（{', '.join(d.strftime('%m/%d') for d in target_dates)}）のシフトを {deleted} 件削除しました。"
            else:
                latest_s = PartTimeShift.objects.order_by('-id').first()
                if latest_s:
                    d_label = latest_s.shift_date.strftime('%Y/%m/%d')
                    latest_s.delete()
                    action_summary = f"直近に登録された {d_label} のバイトシフトを1件削除しました。"
                else:
                    action_summary = "削除できるシフトが見つかりませんでした。"
        else:
            if not target_dates:
                target_dates = [date.today()]
            cmd_no_dates = re.sub(r'\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?|\d{1,2}[月/]\d{1,2}日?', ' ', cmd)
            t_matches = re.findall(
                r'(\d{1,2})(?::(\d{2}))?\s*(?:時)?\s*(?:〜|~|から|-)\s*(\d{1,2})(?::(\d{2}))?',
                cmd_no_dates,
            )
            start_t, end_t = time(17, 0), time(22, 0)
            if t_matches:
                sh, sm = int(t_matches[0][0]), int(t_matches[0][1] or 0)
                eh, em = int(t_matches[0][2]), int(t_matches[0][3] or 0)
                if 0 <= sh <= 23 and 0 <= sm <= 59 and 0 <= eh <= 23 and 0 <= em <= 59:
                    start_t, end_t = time(sh, sm), time(eh, em)
            for d in target_dates:
                PartTimeShift.objects.create(workplace="アルバイト", shift_date=d, start_time=start_t, end_time=end_t, hourly_wage=setting.default_hourly_wage)
            action_summary = f"バイトシフトを {len(target_dates)} 件登録しました。"
    else:
        action_summary = "指示を実行しました。"

    AICommandLog.objects.create(user_command=raw_cmd[:300], ai_action_summary=action_summary[:500])
    messages.success(request, action_summary)
    return redirect_with_state(return_month, return_tab, cmd_open=True)


ai_manage_app = ai_execute_command
update_subject_credits = save_subject_master


def clear_ai_logs(request):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '')
        return_tab = request.POST.get('return_tab', 'overview')
        AICommandLog.objects.exclude(user_command__startswith='[').delete()
        return redirect_with_state(return_month, return_tab, cmd_open=True)
    return redirect('dashboard')


# ==========================================
# 1. 授業・試験/レポート・シフト・就活・筋トレ・ToDo・休校日管理
# ==========================================
def save_course(request):
    if request.method == 'POST':
        course_id = request.POST.get('course_id', '').strip()
        return_month = request.POST.get('return_month', '').strip()
        return_tab = request.POST.get('return_tab', 'timetable')

        class_date_str = request.POST.get('class_date', '').strip()
        selected_dates_str = request.POST.get('selected_dates', '').strip()

        raw_periods = request.POST.getlist('period')
        parsed_periods = set()
        for rp in raw_periods:
            for part in str(rp).split(','):
                p_val = safe_int(part.strip(), 0)
                if p_val in (1, 2, 3):
                    parsed_periods.add(p_val)
        periods = sorted(list(parsed_periods)) if parsed_periods else [1]
        period = periods[0]

        raw_input_name = request.POST.get('name', '').strip()
        auto_number = (request.POST.get('auto_number') == 'yes')
        teacher = request.POST.get('teacher', '').strip()
        has_unit_exam = (request.POST.get('has_unit_exam', 'yes') == 'yes')
        credits = safe_int(request.POST.get('credits'), 2) if has_unit_exam else 0
        status = request.POST.get('status', 'scheduled')
        raw_color = request.POST.get('color', 'auto').strip() or 'auto'
        memo = request.POST.get('memo', '').strip()

        if not raw_input_name:
            messages.error(request, "授業名を入力してください。")
            return redirect_with_state(return_month, return_tab)

        base_subj_name = _strip_course_number(raw_input_name)
        u_name = _strip_course_number(normalize_subject_name(base_subj_name))
        color = pick_unique_subject_color(base_subj_name, raw_color)

        if any(kw in base_subj_name for kw in NO_NUMBER_SUBJECTS):
            auto_number = False

        if NO_EXAM_PATTERN.search(base_subj_name):
            has_unit_exam = False
            credits = 0

        if course_id:
            course = Course.objects.filter(pk=safe_int(course_id)).first()
            if not course:
                return redirect_with_state(return_month, return_tab)

            parsed_d = parse_date_safe(class_date_str, course.class_date)

            h_name = get_holiday_name_for_date(parsed_d)
            if h_name:
                messages.warning(
                    request,
                    f"⚠️ {parsed_d.strftime('%Y/%m/%d')} は「{h_name}」のため授業を登録できません。"
                )
                return redirect_with_state(parsed_d.strftime('%Y-%m'), return_tab)

            conflict = Course.objects.filter(class_date=parsed_d, period=period).exclude(pk=course.pk).first()
            if conflict:
                messages.error(
                    request,
                    f"{parsed_d.strftime('%Y/%m/%d')} の {period}限 には既に「{conflict.name}」が登録されています。"
                )
                return redirect_with_state(parsed_d.strftime('%Y-%m'), return_tab)

            course.class_date = parsed_d
            course.period = period
            course.name = raw_input_name
            course.teacher = teacher
            course.has_unit_exam = has_unit_exam
            course.credits = credits
            course.status = status
            course.color = color
            course.memo = memo
            course.save()

            sync_unified_subject_settings(u_name, has_unit_exam, credits, teacher=teacher if teacher else None, color=color)
            messages.success(request, f"授業「{raw_input_name}」（{parsed_d.strftime('%m/%d')} {period}限）を更新しました。")
            return redirect_with_state(parsed_d.strftime('%Y-%m'), return_tab)

        date_list = []
        if selected_dates_str:
            for part in selected_dates_str.replace('、', ',').split(','):
                d_obj = parse_date_safe(part.strip())
                if d_obj and d_obj not in date_list:
                    date_list.append(d_obj)

        if not date_list and class_date_str:
            d_obj = parse_date_safe(class_date_str)
            if d_obj:
                date_list.append(d_obj)

        date_list.sort()

        input_num = _extract_session_num(raw_input_name)
        existing_same_courses = [
            c for c in Course.objects.filter(period__in=[1, 2, 3]).order_by('class_date', 'period')
            if _strip_course_number(c.name) == base_subj_name or is_same_subject_group(c.unified_name, u_name)
        ]

        max_existing_num = 0
        existing_dates_seen = set()
        for ec in existing_same_courses:
            existing_dates_seen.add(ec.class_date)
            e_num = _extract_session_num(ec.name)
            if e_num is not None and e_num > max_existing_num:
                max_existing_num = e_num

        if input_num is not None:
            next_seq_num = input_num
        else:
            next_seq_num = max(max_existing_num, len(existing_dates_seen)) + 1

        if existing_same_courses:
            ref_c = existing_same_courses[-1]
            if not teacher and ref_c.teacher:
                teacher = ref_c.teacher

        saved_count = 0
        conflict_msgs = []
        holiday_skip_msgs = []

        for d_obj in date_list:
            h_name = get_holiday_name_for_date(d_obj)
            if h_name:
                holiday_skip_msgs.append(f"{d_obj.strftime('%m/%d')}（{h_name}）")
                continue

            same_day_existing = next(
                (ec for ec in existing_same_courses if ec.class_date == d_obj),
                None
            )
            if same_day_existing and _extract_session_num(same_day_existing.name):
                day_seq_num = _extract_session_num(same_day_existing.name)
                advance_after_day = False
            else:
                day_seq_num = next_seq_num
                advance_after_day = True

            day_saved_any = False
            for per in periods:
                existing = Course.objects.filter(class_date=d_obj, period=per).first()
                if existing:
                    conflict_msgs.append(f"{d_obj.strftime('%m/%d')} {per}限（登録済：{existing.name}）")
                    continue

                if auto_number:
                    save_name = _to_circled_name(base_subj_name, day_seq_num)
                else:
                    save_name = raw_input_name

                Course.objects.create(
                    class_date=d_obj,
                    period=per,
                    name=save_name,
                    teacher=teacher,
                    has_unit_exam=has_unit_exam,
                    credits=credits,
                    status=status,
                    color=color,
                    memo=memo,
                )
                saved_count += 1
                day_saved_any = True

            if day_saved_any and advance_after_day:
                next_seq_num += 1

        sync_unified_subject_settings(u_name, has_unit_exam, credits, teacher=teacher if teacher else None, color=color)

        if saved_count > 0:
            period_label = "・".join(f"{p}限" for p in periods)
            messages.success(request, f"授業「{base_subj_name}」（{period_label}）を {saved_count} コマ登録しました。")
        if holiday_skip_msgs:
            messages.warning(
                request,
                f"⚠️ 祝日・休校日・長期休みのため以下の日は授業登録をブロックしました：{', '.join(holiday_skip_msgs)}"
            )
        if conflict_msgs:
            messages.warning(
                request,
                f"1限につき1科目制限のため、登録済みの以下のコマはスキップしました：{', '.join(conflict_msgs)}"
            )

        if date_list:
            return redirect_with_state(date_list[0].strftime('%Y-%m'), return_tab)
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


def update_course_status(request, pk):
    if request.method == 'POST':
        return_tab = request.POST.get('return_tab', 'timetable')
        return_month = request.POST.get('return_month', '')
        course = Course.objects.filter(pk=pk).first()
        if not course:
            if is_ajax_request(request):
                return JsonResponse({'ok': False, 'error': '対象データが見つかりません'})
            return redirect_with_state(return_month, return_tab)

        new_status = request.POST.get('status', 'attended')
        course.status = new_status
        course.save()
        msg = f"「{course.name}」({course.class_date.strftime('%m/%d')} {course.period}限) を【{course.get_status_display()}】に更新しました。"
        if is_ajax_request(request):
            return JsonResponse({
                'ok': True,
                'status': course.status,
                'status_label': course.get_status_display(),
                'message': msg,
            })
        messages.success(request, msg)
        return redirect_with_state(return_month or course.class_date.strftime('%Y-%m'), return_tab)
    return redirect('dashboard')


def attend_all_today_courses(request):
    if request.method == 'POST':
        return_tab = request.POST.get('return_tab', 'overview')
        return_month = request.POST.get('return_month', '')
        today = date.today()
        cnt = Course.objects.filter(class_date=today, period__in=[1, 2, 3]).update(status='attended')
        if cnt > 0:
            messages.success(request, f"本日（{today.strftime('%m/%d')}）の授業 {cnt} コマをすべて【出席済】に更新しました。")
        else:
            messages.info(request, "本日の授業コマは登録されていません。")
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


def delete_course(request, pk):
    if request.method == 'POST':
        return_tab = request.POST.get('return_tab', 'timetable')
        return_month = request.POST.get('return_month', '')
        course = Course.objects.filter(pk=pk).first()
        if course:
            ym = return_month or course.class_date.strftime('%Y-%m')
            name = course.name
            course.delete()
            messages.info(request, f"授業コマ「{name}」を削除しました。")
            return redirect_with_state(ym, return_tab)
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


@require_POST
def save_exam(request):
    exam_id = request.POST.get('exam_id', '').strip()
    return_month = request.POST.get('return_month', '').strip()
    return_tab = request.POST.get('return_tab', 'timetable')
    category = request.POST.get('category', 'unit_exam')
    title = request.POST.get('title', '').strip()
    credits = safe_int(request.POST.get('credits'), 2) if category == 'unit_exam' else 0
    target_date = parse_date_safe(request.POST.get('target_date'), timezone.localdate())
    target_time = parse_time_safe(request.POST.get('target_time'), None)
    detail = request.POST.get('detail', '').strip()
    progress = max(0, min(100, safe_int(request.POST.get('progress'), 0)))

    if title and target_date:
        if category == 'unit_exam' and progress == 100 and has_unpassed_reports(title):
            messages.warning(
                request,
                f"⚠️「{title}」は未合格のレポート課題が残っているため、先にレポートを合格にしてから単位修得試験を合格にしてください。"
            )
            return redirect_with_state(return_month or target_date.strftime('%Y-%m'), return_tab)

        if exam_id:
            exam = ExamTask.objects.filter(pk=safe_int(exam_id)).first()
            if exam:
                exam.category = category
                exam.title = title
                exam.credits = credits
                exam.target_date = target_date
                exam.target_time = target_time
                exam.detail = detail
                exam.progress = progress
                exam.is_completed = (progress == 100)
                exam.save()
                if category == 'unit_exam':
                    sync_unified_subject_settings(title, True, credits)
                messages.success(request, f"「{title}」を更新しました。")
        else:
            ExamTask.objects.create(
                category=category,
                title=title,
                credits=credits,
                target_date=target_date,
                target_time=target_time,
                detail=detail,
                progress=progress,
                is_completed=(progress == 100),
            )
            if category == 'unit_exam':
                sync_unified_subject_settings(title, True, credits)
            credit_str = f"（{credits}単位）" if category == 'unit_exam' else ""
            messages.success(request, f"「{title}」{credit_str}（{target_date.strftime('%m/%d')}）を登録しました。")

        return redirect_with_state(return_month or target_date.strftime('%Y-%m'), return_tab)
    return redirect_with_state(return_month, return_tab)


def update_exam_progress(request, pk):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '')
        return_tab = request.POST.get('return_tab', 'tasks')
        exam = ExamTask.objects.filter(pk=pk).first()
        if exam:
            progress = max(0, min(100, safe_int(request.POST.get('progress'), 0)))

            if exam.category == 'unit_exam' and progress == 100:
                u_name = _strip_course_number(exam.unified_subject_name)
                unpassed_reports = [
                    a for a in ExamTask.objects.filter(category='assignment')
                    if (is_same_subject_group(a.unified_subject_name, u_name) or u_name in a.title)
                    and not a.is_completed
                ]
                if unpassed_reports:
                    messages.warning(
                        request,
                        f"⚠️「{u_name}」のレポート課題がまだ『③レポート合格』になっていません。先にレポートを合格にしてから単位修得試験を合格にしてください。"
                    )
                    return redirect_with_state(return_month, return_tab)

            exam.progress = progress
            exam.is_completed = (progress == 100)
            exam.save()

            if exam.category == 'assignment':
                if progress == 30:
                    messages.info(request, f"📝「{exam.title}」を【① 担任の先生へ提出済】に更新しました。")
                elif progress == 70:
                    messages.info(request, f"📮「{exam.title}」を【② 大学へ提出済（結果待ち）】に更新しました。")
                elif progress == 100:
                    messages.success(request, f"💮「{exam.title}」が【③ レポート合格】になりました！次は試験内容3つを担任の先生へ提出して単位修得試験へ進めます。")
            elif exam.category == 'unit_exam':
                if progress == 40:
                    messages.info(request, f"📋「{exam.title}」の【① 試験内容3つを担任の先生へ確認提出済】に更新しました！本番はこの3つから1つが出題されます。")
                elif progress in (50, 70):
                    messages.info(request, f"✍️「{exam.title}」を【本番試験 受験済（合否結果待ち）】に更新しました。")
                elif progress == 100:
                    messages.success(request, f"🎓 単位修得試験「{exam.title}」合格おめでとうございます！ {exam.credits}単位が修得済に加算されました。")

            if is_ajax_request(request):
                return JsonResponse({'ok': True, 'progress': exam.progress, 'is_completed': exam.is_completed})
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


@require_POST
def toggle_exam_complete(request, pk):
    return_month = request.POST.get('return_month', '')
    return_tab = request.POST.get('return_tab', 'tasks')
    exam = ExamTask.objects.filter(pk=pk).first()
    if not exam:
        return redirect_with_state(return_month, return_tab)

    if not exam.is_completed and exam.category == 'unit_exam' and has_unpassed_reports(exam.title):
        u_name = _strip_course_number(exam.unified_subject_name)
        messages.warning(
            request,
            f"⚠️「{u_name}」のレポートがまだ合格していません（①担任提出→②大学提出→③レポート合格の後に単位修得試験を合格にできます）。"
        )
        return redirect_with_state(return_month, return_tab)

    exam.is_completed = not exam.is_completed
    if exam.is_completed:
        exam.progress = 100
    else:
        exam.progress = 70 if exam.category == 'assignment' else 50
    exam.save()

    if exam.is_completed and exam.category == 'unit_exam':
        messages.success(request, f"🎓 単位修得試験「{exam.title}」を合格にし、{exam.credits}単位を修得済に加算しました！")
    elif exam.is_completed and exam.category == 'assignment':
        messages.success(request, f"💮 レポート「{exam.title}」を【③ レポート合格】にしました！これで単位修得試験を受験できます。")
    return redirect_with_state(return_month, return_tab)


def delete_exam(request, pk):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '')
        return_tab = request.POST.get('return_tab', 'tasks')
        ExamTask.objects.filter(pk=pk).delete()
        messages.info(request, "試験・課題データを削除しました。")
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


def save_shift(request):
    if request.method == 'POST':
        shift_id = request.POST.get('shift_id', '').strip()
        return_month = request.POST.get('return_month', '').strip()
        return_tab = request.POST.get('return_tab', 'payroll')

        shift_date_str = request.POST.get('shift_date', '').strip()
        selected_dates_str = request.POST.get('selected_dates', '').strip()

        workplace = request.POST.get('workplace', 'アルバイト').strip() or 'アルバイト'
        start_time = parse_time_safe(request.POST.get('start_time'), time(17, 0))
        end_time = parse_time_safe(request.POST.get('end_time'), time(22, 0))
        break_minutes = safe_int(request.POST.get('break_minutes'), 0)
        hourly_wage = safe_int(request.POST.get('hourly_wage'), 1626)
        memo = request.POST.get('memo', '').strip()

        if shift_id:
            shift = PartTimeShift.objects.filter(pk=safe_int(shift_id)).first()
            if not shift:
                return redirect_with_state(return_month, return_tab)
            parsed_d = parse_date_safe(shift_date_str, shift.shift_date)
            shift.shift_date = parsed_d
            shift.workplace = workplace
            shift.start_time = start_time
            shift.end_time = end_time
            shift.break_minutes = break_minutes
            shift.hourly_wage = hourly_wage
            shift.memo = memo
            shift.save()
            messages.success(request, f"{parsed_d.strftime('%m/%d')} のシフトを更新しました。")
            return redirect_with_state(return_month or parsed_d.strftime('%Y-%m'), return_tab)

        date_list = []
        if selected_dates_str:
            for part in selected_dates_str.replace('、', ',').split(','):
                d_obj = parse_date_safe(part.strip())
                if d_obj and d_obj not in date_list:
                    date_list.append(d_obj)

        if not date_list and shift_date_str:
            d_obj = parse_date_safe(shift_date_str)
            if d_obj:
                date_list.append(d_obj)

        for d_obj in date_list:
            PartTimeShift.objects.create(
                workplace=workplace,
                shift_date=d_obj,
                start_time=start_time,
                end_time=end_time,
                break_minutes=break_minutes,
                hourly_wage=hourly_wage,
                memo=memo,
            )

        if date_list:
            messages.success(request, f"アルバイトシフトを {len(date_list)} 件保存しました。")
            return redirect_with_state(return_month or date_list[0].strftime('%Y-%m'), return_tab)

        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


def delete_shift(request, pk):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '')
        return_tab = request.POST.get('return_tab', 'payroll')
        shift = PartTimeShift.objects.filter(pk=pk).first()
        if shift:
            ym = return_month or shift.shift_date.strftime('%Y-%m')
            shift.delete()
            messages.info(request, "シフトを削除しました。")
            return redirect_with_state(ym, return_tab)
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


def save_career(request):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '')
        return_tab = request.POST.get('return_tab', 'career')
        career_id = request.POST.get('career_id', '').strip()
        item_type = request.POST.get('item_type', 'job')
        title = request.POST.get('title', '').strip()
        role_or_goal = request.POST.get('role_or_goal', '').strip()
        stage = request.POST.get('stage', 'prep')
        start_date = parse_date_safe(request.POST.get('start_date'), None)
        target_date = parse_date_safe(request.POST.get('target_date'), None)
        note = request.POST.get('note', '').strip()

        if title:
            if career_id:
                item = CareerItem.objects.filter(pk=safe_int(career_id)).first()
                if item:
                    item.item_type = item_type
                    item.title = title
                    item.role_or_goal = role_or_goal
                    item.stage = stage
                    item.start_date = start_date
                    item.target_date = target_date
                    item.note = note
                    item.save()
                    messages.success(request, f"キャリア項目「{title}」を更新しました。")
            else:
                CareerItem.objects.create(
                    item_type=item_type,
                    title=title,
                    role_or_goal=role_or_goal,
                    stage=stage,
                    start_date=start_date,
                    target_date=target_date,
                    note=note,
                )
                messages.success(request, f"キャリア項目「{title}」を登録しました。")
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


def advance_career_stage(request, pk):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '')
        return_tab = request.POST.get('return_tab', 'career')
        item = CareerItem.objects.filter(pk=pk).first()
        if not item:
            return redirect_with_state(return_month, return_tab)

        stage_order = ['prep', 'entry', 'test', 'interview', 'offer']
        try:
            idx = stage_order.index(item.stage)
            next_idx = (idx + 1) % len(stage_order)
            item.stage = stage_order[next_idx]
        except ValueError:
            item.stage = 'entry'
        item.save()
        msg = f"「{item.title}」を【{item.get_stage_display()}】に進めました。"
        if is_ajax_request(request):
            return JsonResponse({'ok': True, 'stage': item.stage, 'stage_label': item.get_stage_display(), 'message': msg})
        messages.success(request, msg)
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


def retreat_career_stage(request, pk):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '')
        return_tab = request.POST.get('return_tab', 'career')
        item = CareerItem.objects.filter(pk=pk).first()
        if not item:
            return redirect_with_state(return_month, return_tab)

        stage_order = ['prep', 'entry', 'test', 'interview', 'offer']
        try:
            idx = stage_order.index(item.stage)
            prev_idx = (idx - 1) % len(stage_order)
            item.stage = stage_order[prev_idx]
        except ValueError:
            item.stage = 'prep'
        item.save()
        msg = f"「{item.title}」を【{item.get_stage_display()}】に戻しました。"
        if is_ajax_request(request):
            return JsonResponse({'ok': True, 'stage': item.stage, 'stage_label': item.get_stage_display(), 'message': msg})
        messages.info(request, msg)
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


def delete_career(request, pk):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '')
        return_tab = request.POST.get('return_tab', 'career')
        CareerItem.objects.filter(pk=pk).delete()
        messages.info(request, "キャリア項目を削除しました。")
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


def save_fitness(request):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '')
        return_tab = request.POST.get('return_tab', 'fitness')
        fitness_id = request.POST.get('fitness_id', '').strip()
        log_date = parse_date_safe(request.POST.get('log_date'), date.today())
        workout_type = request.POST.get('workout_type', 'strength_cardio')
        duration_min = safe_int(request.POST.get('duration_min'), 60)
        protein_g = safe_int(request.POST.get('protein_g'), 120)
        memo = request.POST.get('memo', '').strip()

        if fitness_id:
            fl = FitnessLog.objects.filter(pk=safe_int(fitness_id)).first()
            if fl:
                fl.log_date = log_date
                fl.workout_type = workout_type
                fl.duration_min = duration_min
                fl.protein_g = protein_g
                fl.memo = memo
                fl.save()
                messages.success(request, f"{log_date.strftime('%m/%d')} のヘルスケア・筋トレ記録を更新しました。")
        else:
            FitnessLog.objects.create(
                log_date=log_date,
                workout_type=workout_type,
                duration_min=duration_min,
                protein_g=protein_g,
                memo=memo,
            )
            messages.success(request, f"{log_date.strftime('%m/%d')} のヘルスケア・筋トレ記録を保存しました。")
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


def delete_fitness(request, pk):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '')
        return_tab = request.POST.get('return_tab', 'fitness')
        FitnessLog.objects.filter(pk=pk).delete()
        messages.info(request, "筋トレ記録を削除しました。")
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


def save_todo(request):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '')
        return_tab = request.POST.get('return_tab', 'tasks')
        todo_id = request.POST.get('todo_id', '').strip()
        task = request.POST.get('task', '').strip()
        priority = request.POST.get('priority', 'mid')

        if task:
            if todo_id:
                todo = QuickTodo.objects.filter(pk=safe_int(todo_id)).first()
                if todo:
                    todo.task = task
                    todo.priority = priority
                    todo.save()
                    messages.success(request, "ToDoを更新しました。")
            else:
                QuickTodo.objects.create(task=task, priority=priority)
                messages.success(request, "ToDoを追加しました。")
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


def toggle_todo(request, pk):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '')
        return_tab = request.POST.get('return_tab', 'tasks')
        todo = QuickTodo.objects.filter(pk=pk).first()
        if not todo:
            if is_ajax_request(request):
                return JsonResponse({'ok': False})
            return redirect_with_state(return_month, return_tab)

        todo.is_done = not todo.is_done
        todo.save()
        if is_ajax_request(request):
            return JsonResponse({
                'ok': True,
                'is_done': todo.is_done,
                'message': f"ToDo「{todo.task}」を{'完了' if todo.is_done else '未完了'}にしました。"
            })
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


def clear_completed_todos(request):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '')
        return_tab = request.POST.get('return_tab', 'tasks')
        cnt, _ = QuickTodo.objects.filter(is_done=True).delete()
        if cnt > 0:
            messages.info(request, f"完了済みのToDoを {cnt} 件整理しました。")
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


def delete_todo(request, pk):
    if request.method == 'POST':
        return_month = request.POST.get('return_month', '')
        return_tab = request.POST.get('return_tab', 'tasks')
        QuickTodo.objects.filter(pk=pk).delete()
        return redirect_with_state(return_month, return_tab)
    return redirect('dashboard')


def save_holiday(request):
    if request.method == "POST":
        return_month = request.POST.get("return_month", "").strip()
        return_tab = request.POST.get("return_tab", "calendar").strip()
        title = request.POST.get("title", "").strip()
        holiday_type = request.POST.get("holiday_type", "school_off")
        start_str = request.POST.get("start_date", "")
        end_str = request.POST.get("end_date", "") or start_str
        memo = request.POST.get("memo", "").strip()

        if title and start_str:
            s_date = parse_date_safe(start_str, date.today())
            e_date = parse_date_safe(end_str, s_date)
            if e_date < s_date:
                s_date, e_date = e_date, s_date
            SchoolHoliday.objects.create(
                title=title,
                holiday_type=holiday_type,
                start_date=s_date,
                end_date=e_date,
                memo=memo,
            )
            messages.success(
                request,
                f"🏖️ 休校日・長期休み「{title}（{s_date}〜{e_date}）」を登録しました（期間中の授業登録をロックしました）。",
            )
            return redirect_with_state(return_month or s_date.strftime('%Y-%m'), return_tab)
        return redirect_with_state(return_month, return_tab)
    return redirect("dashboard")


def delete_holiday(request, pk):
    if request.method == "POST":
        return_month = request.POST.get("return_month", "").strip()
        return_tab = request.POST.get("return_tab", "calendar").strip()
        h = SchoolHoliday.objects.filter(pk=pk).first()
        if h:
            title = h.title
            h.delete()
            messages.info(request, f"休校日・長期休み「{title}」を解除しました。")
        return redirect_with_state(return_month, return_tab)
    return redirect("dashboard")