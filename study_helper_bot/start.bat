@echo off
chcp 65001 > nul
cd /d "%~dp0"

echo ========================================
echo       StudyBuddy - запуск бота
echo ========================================

if not exist ".env" (
    echo Не найден файл .env.
    echo Скопируй .env.example и назови копию .env, затем заполни оба ключа.
    pause
    exit /b 1
)

echo Проверяю и устанавливаю библиотеки...
py -m pip install -r requirements.txt
if errorlevel 1 (
    echo Не удалось установить библиотеки. Проверь Python и интернет.
    pause
    exit /b 1
)

echo Запускаю StudyBuddy...
py bot.py
if errorlevel 1 (
    echo Бот завершился с ошибкой. Прочитай сообщение выше.
    pause
)
