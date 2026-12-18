# planner_app/models.py
import functools
import os
import re
import unicodedata
from datetime import datetime, time, timedelta
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone


WEEKDAY_JP = ['月', '火', '水', '木', '金', '土', '日']

PERIOD_TIMES = {
    1: "09:30 - 11:00",
    2: "11:10 - 12:40",
    3: "13:40 - 15:10",
}

SUBJECT_COLOR_CHOICES = [
    ('#dbeafe', 'ブルー'),
    ('#d1fae5', 'グリーン'),
    ('#fef3c7', 'イエロー'),
    ('#fce7f3', 'ピンク'),
    ('#ede9fe', 'パープル'),
    ('#ffedd5', 'オレンジ'),
    ('#cffafe', 'シアン（水色）'),
    ('#ecfccb', 'ライム（黄緑）'),
    ('#e0e7ff', 'インディゴ（藍）'),
    ('#ffe4e6', 'ローズ（赤系）'),
    ('#ccfbf1', 'ティール（青緑）'),
    ('#f3e8ff', 'ラベンダー'),
]


@functools.lru_cache(maxsize=4096)
def normalize_subject_name(name: str) -> str:
    """科目名を正規化する（末尾の回数数字・①〜㉚・ローマ数字は1科目に統合し、SPI/AIや課題解決演習は壊さない）"""
    if not name:
        return ""
    s = unicodedata.normalize("NFKC", str(name)).strip()
    # 末尾に付いた試験・レポート・課題ラベルを除去
    s = re.sub(
        r"[\s ]*(?:単位修得試験|単位試験|レポート課題|課題レポート|確認テスト|小テスト|レポート|テスト|課題|試験)\s*$",
        "",
        s,
    )
    # 末尾の回数表記（1, 2, 12, ①〜㉚, 第○回, Ⅰ〜Ⅹ）を除去（※SPIやAIの末尾Iは消さない）
    s = re.sub(
        r"[\s ]*(?:第?\d+[回講]?|[①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳㉑㉒㉓㉔㉕㉖㉗㉘㉙㉚]+|(?<![A-Za-z])(?:I{1,3}|IV|VI{1,3}|IX|X))\s*$",
        "",
        s,
    )
    s = re.sub(r"[\s ]+", " ", s).strip()
    return s


class MonthlySetting(models.Model):
    PAY_CYCLE_CHOICES = [
        ('cur21_next20', '当月21日 〜 翌月20日'),
        ('prev21_cur20', '前月21日 〜 当月20日'),
    ]

    target_month = models.CharField(max_length=7, unique=True, db_index=True)
    fixed_transport_fee = models.PositiveIntegerField(default=0)
    default_hourly_wage = models.PositiveIntegerField(default=1626)
    pay_cycle = models.CharField(max_length=20, choices=PAY_CYCLE_CHOICES, default='cur21_next20')
    annual_tax_wall = models.PositiveIntegerField(default=1360000)
    # 環境変数 GEMINI_API_KEY が設定されている場合はそちらを優先（DB保存は後方互換用）
    gemini_api_key = models.CharField(max_length=255, blank=True, default='')

    class Meta:
        ordering = ['-target_month']

    def __str__(self):
        return f"{self.target_month} (時給¥{self.default_hourly_wage:,} / 交通費¥{self.fixed_transport_fee:,})"

    @classmethod
    def get_effective_api_key(cls, setting=None) -> str:
        env_key = os.environ.get('GEMINI_API_KEY', '').strip()
        if env_key:
            return env_key
        if setting and setting.gemini_api_key:
            return setting.gemini_api_key.strip()
        row = cls.objects.exclude(gemini_api_key='').first()
        return row.gemini_api_key.strip() if row else ''


class Subject(models.Model):
    """履修科目マスター（Course・ExamTask の親テーブル）"""
    name = models.CharField(max_length=150, unique=True)
    subject_key = models.CharField(max_length=150, db_index=True, blank=True, default='')
    teacher = models.CharField(max_length=100, blank=True, default='')
    has_unit_exam = models.BooleanField(default=True)
    credits = models.PositiveSmallIntegerField(default=2, validators=[MaxValueValidator(20)])
    color = models.CharField(max_length=20, choices=SUBJECT_COLOR_CHOICES, default='#dbeafe')
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['name']

    def save(self, *args, **kwargs):
        self.name = self.name.strip()
        self.subject_key = normalize_subject_name(self.name)
        if not self.has_unit_exam:
            self.credits = 0
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} ({self.credits}単位)"


class Course(models.Model):
    PERIOD_CHOICES = [
        (0, '科目マスター（旧互換）'),
        (1, '1限 (09:30-11:00)'),
        (2, '2限 (11:10-12:40)'),
        (3, '3限 (13:40-15:10)'),
    ]
    STATUS_CHOICES = [
        ('scheduled', '予定'),
        ('attended', '出席済'),
        ('absent', '欠席'),
    ]
    COLOR_CHOICES = SUBJECT_COLOR_CHOICES

    subject = models.ForeignKey(
        Subject,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='courses',
    )
    class_date = models.DateField(db_index=True)
    period = models.PositiveSmallIntegerField(
        choices=PERIOD_CHOICES,
        default=1,
        validators=[MaxValueValidator(3)],
    )
    name = models.CharField(max_length=150)
    subject_key = models.CharField(max_length=150, db_index=True, blank=True, default='')
    teacher = models.CharField(max_length=100, blank=True, default='')
    has_unit_exam = models.BooleanField(default=True)
    credits = models.PositiveSmallIntegerField(default=2, validators=[MaxValueValidator(20)])
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='scheduled')
    color = models.CharField(max_length=20, choices=COLOR_CHOICES, default='#dbeafe')
    memo = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['class_date', 'period']
        constraints = [
            models.UniqueConstraint(
                fields=['class_date', 'period'],
                condition=models.Q(period__in=[1, 2, 3]),
                name='uniq_course_slot',
            ),
            models.CheckConstraint(
                condition=models.Q(period__gte=0, period__lte=3),
                name='course_period_0_3',
            ),
        ]

    def save(self, *args, **kwargs):
        self.subject_key = normalize_subject_name(self.name)
        if not self.has_unit_exam:
            self.credits = 0
        super().save(*args, **kwargs)

    @property
    def unified_name(self) -> str:
        if self.subject_id:
            return self.subject.name
        return self.subject_key or normalize_subject_name(self.name)

    @property
    def weekday_jp(self) -> str:
        return WEEKDAY_JP[self.class_date.weekday()]

    @property
    def period_time_str(self) -> str:
        return PERIOD_TIMES.get(self.period, '')

    def __str__(self):
        return f"{self.class_date} {self.period}限 {self.name}"


class ExamTask(models.Model):
    CATEGORY_CHOICES = [
        ('unit_exam', '単位修得試験'),
        ('exam', '定期・確認テスト'),
        ('assignment', 'レポート・課題'),
        ('cert', '資格試験'),
    ]

    subject = models.ForeignKey(
        Subject,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='exams',
    )
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default='unit_exam', db_index=True)
    title = models.CharField(max_length=200)
    credits = models.PositiveSmallIntegerField(default=2, validators=[MaxValueValidator(20)])
    target_date = models.DateField(db_index=True)
    target_time = models.TimeField(null=True, blank=True)
    detail = models.TextField(blank=True, default='')
    progress = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(100)])
    is_completed = models.BooleanField(default=False)

    class Meta:
        ordering = ['is_completed', 'target_date', models.F('target_time').asc(nulls_last=True)]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(progress__gte=0, progress__lte=100),
                name='exam_progress_0_100',
            ),
        ]

    def save(self, *args, **kwargs):
        self.progress = max(0, min(100, int(self.progress or 0)))
        if self.category != 'unit_exam':
            self.credits = 0
        super().save(*args, **kwargs)

    @property
    def unified_subject_name(self) -> str:
        if self.subject_id:
            return self.subject.name
        return normalize_subject_name(self.title)

    @property
    def weekday_jp(self) -> str:
        return WEEKDAY_JP[self.target_date.weekday()]

    @property
    def days_left(self) -> int:
        return (self.target_date - timezone.localdate()).days

    def __str__(self):
        return f"{self.target_date} [{self.get_category_display()}] {self.title}"


class PartTimeShift(models.Model):
    workplace = models.CharField(max_length=100, default='アルバイト')
    shift_date = models.DateField(db_index=True)
    start_time = models.TimeField(default=time(17, 0))
    end_time = models.TimeField(default=time(22, 0))
    break_minutes = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(720)])
    hourly_wage = models.PositiveIntegerField(default=1626)
    memo = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['shift_date', 'start_time']

    def clean(self):
        if self.start_time == self.end_time:
            raise ValidationError("開始時間と終了時間に同じ時刻は設定できません。")

    def _get_datetimes(self):
        start_dt = datetime.combine(self.shift_date, self.start_time)
        end_dt = datetime.combine(self.shift_date, self.end_time)
        if self.end_time < self.start_time:
            end_dt += timedelta(days=1)
        return start_dt, end_dt

    @property
    def effective_minutes(self) -> int:
        start_dt, end_dt = self._get_datetimes()
        if end_dt <= start_dt:
            return 0
        total_min = int((end_dt - start_dt).total_seconds() // 60)
        return max(0, total_min - self.break_minutes)

    @property
    def work_hours(self) -> float:
        return round(self.effective_minutes / 60.0, 2)

    @property
    def wage_pay(self) -> int:
        """深夜割増（22:00〜翌05:00は1.25倍）をループなし整数演算（四捨五入）で算出"""
        start_dt, end_dt = self._get_datetimes()
        effective = self.effective_minutes
        if effective == 0:
            return 0
        night = 0
        d = start_dt.date() - timedelta(days=1)
        while datetime.combine(d, time(22, 0)) < end_dt:
            ws = datetime.combine(d, time(22, 0))
            we = ws + timedelta(hours=7)  # 22:00 -> 翌05:00
            overlap_sec = (min(we, end_dt) - max(ws, start_dt)).total_seconds()
            if overlap_sec > 0:
                night += int(overlap_sec // 60)
            d += timedelta(days=1)
        night = min(night, effective)
        normal = effective - night
        return (self.hourly_wage * (normal * 4 + night * 5) + 120) // 240

    @property
    def weekday_jp(self) -> str:
        return WEEKDAY_JP[self.shift_date.weekday()]

    def __str__(self):
        return f"{self.shift_date} {self.start_time.strftime('%H:%M')}-{self.end_time.strftime('%H:%M')} {self.workplace}"


class Bill(models.Model):
    """支出・請求・レシート専用テーブル（AICommandLogから分離）"""
    CATEGORY_CHOICES = [
        ('food', '食費・スーパー'),
        ('utility', '光熱費・通信・家賃'),
        ('installment', '分割払・クレカ請求'),
        ('sub', 'ジム・サブスク・自己投資'),
        ('transit', '交通費・Suica/PASMO'),
        ('other', '日用品・その他'),
    ]
    STATUS_CHOICES = [
        ('paid', '支払済'),
        ('unpaid', '未払（請求中）'),
    ]
    METHOD_CHOICES = [
        ('cash_ic', 'Suica / PASMO / 電子マネー'),
        ('card', 'クレジットカード / デビット'),
        ('installment', '0%分割 / あと払い (Paidy等)'),
        ('bank', '口座振替 / 銀行振込 / 現金'),
    ]

    title = models.CharField(max_length=150)
    amount = models.PositiveIntegerField(default=0)
    category = models.CharField(max_length=30, choices=CATEGORY_CHOICES, default='food', db_index=True)
    bill_date = models.DateField(db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='paid', db_index=True)
    payment_method = models.CharField(max_length=30, choices=METHOD_CHOICES, default='cash_ic')
    memo = models.TextField(blank=True, default='')
    receipt_file = models.FileField(upload_to='receipts/%Y/%m/', null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-bill_date', '-id']

    @property
    def is_paid(self) -> bool:
        return self.status == 'paid'

    @property
    def weekday_jp(self) -> str:
        return WEEKDAY_JP[self.bill_date.weekday()]

    def __str__(self):
        return f"{self.bill_date} {self.title} ¥{self.amount:,}"


class PracticeLog(models.Model):
    """タイピング・コーディング道場の練習ログ専用テーブル"""
    MODE_CHOICES = [
        ('Typing', 'タイピング道場'),
        ('Coding', 'コーディング道場'),
    ]

    mode = models.CharField(max_length=20, choices=MODE_CHOICES, default='Typing', db_index=True)
    title = models.CharField(max_length=200)
    summary = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"[{self.mode}] {self.title}"


class CareerItem(models.Model):
    TYPE_CHOICES = [
        ('spi', 'SPI・テスト対策'),
        ('job', '企業選考・インターン'),
        ('es_interview', 'ES・面接対策'),
        ('event', '説明会・イベント'),
        ('cert', '資格・ポートフォリオ'),
    ]
    STAGE_CHOICES = [
        ('prep', '準備中・対策学習'),
        ('entry', '申込・ES提出済'),
        ('test', 'SPI・テスト受験'),
        ('interview', '面接選考中'),
        ('offer', '内定・目標達成'),
    ]

    item_type = models.CharField(max_length=20, choices=TYPE_CHOICES, default='job')
    title = models.CharField(max_length=150)
    role_or_goal = models.CharField(max_length=150, blank=True, default='')
    stage = models.CharField(max_length=20, choices=STAGE_CHOICES, default='prep', db_index=True)
    start_date = models.DateField(null=True, blank=True)
    target_date = models.DateField(null=True, blank=True, db_index=True)
    note = models.TextField(blank=True, default='')

    class Meta:
        ordering = [models.F('target_date').asc(nulls_last=True), '-id']

    def __str__(self):
        return f"[{self.get_stage_display()}] {self.title}"


class FitnessLog(models.Model):
    WORKOUT_CHOICES = [
        ('strength_cardio', '筋トレ＋有酸素'),
        ('strength', '筋トレ（ウェイト）'),
        ('cardio', '有酸素（ラン・バイク）'),
        ('stretch', 'ストレッチ・リカバリー'),
        ('rest', '休養・食事管理のみ'),
    ]

    log_date = models.DateField(db_index=True)
    workout_type = models.CharField(max_length=30, choices=WORKOUT_CHOICES, default='strength_cardio')
    duration_min = models.PositiveSmallIntegerField(default=60, validators=[MaxValueValidator(1440)])
    protein_g = models.PositiveSmallIntegerField(default=120, validators=[MaxValueValidator(1000)])
    memo = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['-log_date', '-id']

    def __str__(self):
        return f"{self.log_date} {self.get_workout_type_display()} ({self.duration_min}分)"


class QuickTodo(models.Model):
    PRIORITY_CHOICES = [
        ('high', '高'),
        ('mid', '中'),
        ('low', '低'),
    ]

    task = models.CharField(max_length=200)
    priority = models.CharField(max_length=10, choices=PRIORITY_CHOICES, default='mid')
    is_done = models.BooleanField(default=False, db_index=True)

    class Meta:
        ordering = ['is_done', '-id']

    def __str__(self):
        return f"[{'済' if self.is_done else '未'}] {self.task}"


class AICommandLog(models.Model):
    user_command = models.CharField(max_length=300, db_index=True)
    ai_action_summary = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.user_command[:40]}"


class SchoolHoliday(models.Model):
    TYPE_CHOICES = [
        ('school_off', '休校日・創立記念日等'),
        ('summer', '夏休み'),
        ('winter', '冬休み'),
        ('spring', '春休み'),
    ]

    title = models.CharField(max_length=100)
    holiday_type = models.CharField(max_length=20, choices=TYPE_CHOICES, default='school_off')
    start_date = models.DateField(db_index=True)
    end_date = models.DateField(db_index=True)
    memo = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['start_date']
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_date__gte=models.F('start_date')),
                name='holiday_end_gte_start',
            ),
        ]

    def clean(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError("終了日は開始日以降の日付を指定してください。")

    def __str__(self):
        return f"{self.title} ({self.start_date}〜{self.end_date})"