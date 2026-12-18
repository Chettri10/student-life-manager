# Student Life Manager (Django Web App)

大学生活の履修・試験管理、アルバイトのシフト・給与計算、AIプロンプトのログ管理を一元化するフルスタックWebアプリケーションです。  
A full-stack personal management web application built with Python and Django to organize university coursework, part-time work wages, and AI command logs.

## 開発背景 / Motivation
大学での履修・試験スケジュール、アルバイトのシフト管理、日々の学習で活用するAIプロンプトが別々のツールに散らばっていた課題を解決するため、自分の実生活に合わせて設計・開発した個人プロダクトです。

## 主な機能 / Key Features
- **大学・試験管理 / Course & Exam Tracker:** 履修科目の進捗、レポート・試験日程を一元管理
- **シフト・給与計算 / Shift & Wage Calculator:** アルバイトの勤務時間を記録し、月次・日次の給与を自動計算
- **AIコマンドログ / AI Command & Prompt Log:** 学習や開発で使用した有用なプロンプト・AI活用履歴を整理して再利用可能に管理

## 技術スタック / Tech Stack
- **Backend:** Python, Django
- **Frontend:** HTML / CSS / JavaScript
- **Database:** SQLite / SQL
- **Tools:** VS Code, Git / GitHub

## ローカル起動方法 / Local Setup
```bash
git clone [https://github.com/Chettri10/student-life-manager.git](https://github.com/Chettri10/student-life-manager.git)
cd student-life-manager
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

## 今後の改善予定 / Future Improvements
- ダッシュボードの可視化（グラフによる学習時間・収入推移の表示）
- テストコードの拡充およびクラウド環境へのデプロイ
