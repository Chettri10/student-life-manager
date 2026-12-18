# planner_app/urls.py
from django.urls import path
from . import views

urlpatterns = [
    # メイン画面
    path('', views.dashboard, name='dashboard'),

    # ⌨️ 日本語タイピング道場 ＆ 💻 マルチ言語コーディング道場（専用独立画面）
    path('typing/', views.typing_practice, name='typing_practice'),
    path('coding/', views.coding_practice, name='coding_practice'),

    # 🧪 コード自動採点ジャッジ・AI問題生成・練習スコア記録API
    path('api/coding/run/', views.api_run_python_code, name='api_run_python_code'),
    path('api/coding/generate/', views.api_generate_coding_problem, name='api_generate_coding_problem'),
    path('api/practice/record/', views.api_record_practice, name='api_record_practice'),

    # ✨ AIサポート（自然言語でのアプリ管理・重複データの自動整理・APIキー保存・履歴削除）
    path('ai/execute/', views.ai_execute_command, name='ai_execute_command'),
    path('ai/organize/', views.ai_auto_organize, name='ai_auto_organize'),
    path('ai/api-key/save/', views.save_ai_api_key, name='save_ai_api_key'),
    path('ai/log/clear/', views.clear_ai_logs, name='clear_ai_logs'),

    # ⚡ 非同期（ドラッグ＆ドロップ・ノーリロード操作）APIエンドポイント
    path('api/course/move/', views.api_move_course, name='api_move_course'),
    path('api/career/stage/', views.api_update_career_stage, name='api_update_career_stage'),

    # 📥 エクスポート（Excel対応CSV・Mac/iPhone対応iCalendar(.ics)・フルバックアップJSON）＆ 復元
    path('export/payroll-csv/', views.export_payroll_csv, name='export_payroll_csv'),
    path('export/timetable-csv/', views.export_timetable_csv, name='export_timetable_csv'),
    path('export/bills-csv/', views.export_bills_csv, name='export_bills_csv'),
    path('export/calendar-ics/', views.export_ical_ics, name='export_ical_ics'),
    path('export/backup-json/', views.export_full_backup_json, name='export_full_backup_json'),
    path('import/backup-json/', views.import_backup_json, name='import_backup_json'),

    # 月ごとの固定設定（月額固定交通費・標準時給・21日〜翌月20日給与サイクル）
    path('monthly-setting/save/', views.save_monthly_setting, name='save_monthly_setting'),

    # 📚 科目マスター直接管理（科目の新規登録・編集・重複科目の統合・一括削除）
    path('subject/save/', views.save_subject_master, name='save_subject_master'),
    path('subject/delete/', views.delete_subject_master, name='delete_subject_master'),
    path('subject/update-credits/', views.save_subject_master, name='update_subject_credits'),

    # 🎓 授業スケジュール（1限1科目制限・出欠切替・本日分一括出席・削除）
    path('course/save/', views.save_course, name='save_course'),
    path('course/status/<int:pk>/', views.update_course_status, name='update_course_status'),
    path('course/attend-today/', views.attend_all_today_courses, name='attend_all_today_courses'),
    path('course/delete/<int:pk>/', views.delete_course, name='delete_course'),

    # 📝 単位修得試験・レポート課題・定期試験の保存・進捗・合否切替・削除
    path('exam/save/', views.save_exam, name='save_exam'),
    path('exam/progress/<int:pk>/', views.update_exam_progress, name='update_exam_progress'),
    path('exam/toggle/<int:pk>/', views.toggle_exam_complete, name='toggle_exam_complete'),
    path('exam/delete/<int:pk>/', views.delete_exam, name='delete_exam'),

    # 💰 アルバイトシフト（選択月連動・追加・一括追加・編集・削除）
    path('shift/save/', views.save_shift, name='save_shift'),
    path('shift/delete/<int:pk>/', views.delete_shift, name='delete_shift'),

    # 💼 就活・キャリアノート（双方向選考ステップ進行・保存・編集・削除）
    path('career/save/', views.save_career, name='save_career'),
    path('career/advance/<int:pk>/', views.advance_career_stage, name='advance_career_stage'),
    path('career/retreat/<int:pk>/', views.retreat_career_stage, name='retreat_career_stage'),
    path('career/delete/<int:pk>/', views.delete_career, name='delete_career'),

    # 💪 ヘルスケア・筋トレの保存・編集・削除
    path('fitness/save/', views.save_fitness, name='save_fitness'),
    path('fitness/delete/<int:pk>/', views.delete_fitness, name='delete_fitness'),

    # ☑️ ToDoリストの保存・編集・完了切替・完了済一括削除・削除
    path('todo/save/', views.save_todo, name='save_todo'),
    path('todo/toggle/<int:pk>/', views.toggle_todo, name='toggle_todo'),
    path('todo/clear-completed/', views.clear_completed_todos, name='clear_completed_todos'),
    path('todo/delete/<int:pk>/', views.delete_todo, name='delete_todo'),

    # 💸 支出・請求（Bills）＆ レシート画像管理（追加・編集・支払状態切替・削除）
    path('bill/save/', views.save_bill_item, name='save_bill_item'),
    path('bill/toggle/<int:pk>/', views.toggle_bill_status, name='toggle_bill_status'),
    path('bill/delete/<int:pk>/', views.delete_bill_item, name='delete_bill_item'),

    path('holiday/save/', views.save_holiday, name='save_holiday'),
    path('holiday/delete/<int:pk>/', views.delete_holiday, name='delete_holiday'),
]