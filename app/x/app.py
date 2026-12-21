import csv
import io
import json
import os
import tempfile
import threading
import time as _time
from pathlib import Path

import sys
# Standalone xsuite shares the backend's security policy and installed packages.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dotenv import load_dotenv
from flask import Flask, flash, jsonify, redirect, render_template, request, session, url_for

from modules.auth import login_required, require_api_token
from modules.db import (
    delete_cookie,
    get_cookie_by_label,
    get_cookie_by_id,
    get_operation,
    init_db,
    list_cookies,
    list_operations,
    log_operation,
    stats as db_stats,
    upsert_cookie,
    save_tweet,
    list_tweets,
    get_tweet,
    delete_tweet_from_db,
)
from modules.utils import download_to_temp, upload_path, is_url, safe_label, normalize_cookies
from modules.x_login import TwitterLoginAdvanced
from modules.x_post import post_to_x, post_thread_to_x
from modules.x_profile import update_profile_on_x
from modules.x_actions import like_tweet, repost_tweet, reply_to_tweet, quote_tweet, share_copy_link, undo_repost_tweet, undo_like_tweet
from modules.x_bookmark import bookmark_tweet, undo_bookmark_tweet
from modules.x_follow import follow_user
from modules.x_unfollow import unfollow_user
from modules.x_delete import delete_tweet, delete_tweet_by_id

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
COOKIES_DIR = BASE_DIR / 'cookies'
COOKIES_DIR.mkdir(exist_ok=True)

def db_log_action(cookie_label: str, action: str, target: str, ok: bool, error_msg: str = ""):
    """Compatibility wrapper used by some routes; logs into operations table."""
    status = "success" if ok else "error"
    message = "ok" if ok else (error_msg or "error")
    meta = {"target": target}
    try:
        log_operation(action=action, cookie_label=cookie_label, status=status, message=message, meta_json=json.dumps(meta, ensure_ascii=False))
    except Exception:
        # لا نكسر الواجهة إذا فشل اللوق
        pass


def cookie_label_to_path(cookie_label: str):
    """Resolve cookie label to storage_state path inside COOKIES_DIR."""
    cookie_label = (cookie_label or "").strip()
    if not cookie_label:
        return None
    c = get_cookie_by_label(cookie_label)
    if not c:
        return None
    return str(COOKIES_DIR / c["filename"])



def _strong_secret(name: str) -> str:
    """السرّ من البيئة (تورّثه العملية الأم من data/internal_secrets.env). قيمة منشورة
    في المستودع أو غيابه ⇒ سرّ عشوائي لهذه العملية: لا يُقبل افتراضي يعرفه الجميع."""
    import secrets as _secrets

    val = os.getenv(name, '').strip()
    return val if val and val not in ('change-me', 'Mm112233@@') else _secrets.token_urlsafe(32)


ADMIN_USER = os.getenv('XSUITE_ADMIN_USER', 'admin')
ADMIN_PASS = _strong_secret('XSUITE_ADMIN_PASS')
DEFAULT_HEADLESS = os.getenv('XSUITE_DEFAULT_HEADLESS', '0') == '1'

# حالة المهام الجماعية لتسجيل الدخول
bulk_login_tasks = {}
bulk_task_counter = 0

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 42 * 1024 * 1024
# كان 'change-me': من يعرفه (المستودع عام) يزوّر جلسة دخول للوحة ويتحكم بكل الحسابات
app.secret_key = _strong_secret('XSUITE_SECRET_KEY')
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Strict')


@app.before_request
def check_form_origin():
    from urllib.parse import urlsplit
    if request.method not in {"GET", "HEAD", "OPTIONS"} and not (
            request.headers.get("Authorization") or request.headers.get("X-API-Key")):
        origin = request.headers.get("Origin") or request.headers.get("Referer") or ""
        source = urlsplit(origin)
        if source.scheme != request.scheme or source.netloc != request.host:
            return jsonify({"error": "untrusted form origin"}), 403


@app.before_request
def _ensure_db():
    init_db()


# =====================
# System Login (Dashboard)
# =====================
@app.route('/system-login', methods=['GET', 'POST'])
def system_login():
    if request.method == 'GET':
        return render_template('login_system.html')

    u = (request.form.get('username') or '').strip()
    p = (request.form.get('password') or '').strip()
    import hmac as _hmac

    # مقارنة ثابتة الزمن (== تكشف طول التطابق بالتوقيت)
    if _hmac.compare_digest(u, ADMIN_USER) and _hmac.compare_digest(p, ADMIN_PASS):
        session['logged_in'] = True
        return redirect(url_for('dashboard'))
    flash('بيانات الدخول غير صحيحة', 'error')
    return redirect(url_for('system_login'))


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('system_login'))


# =====================
# Dashboard Pages
# =====================
@app.route('/')
@login_required
def dashboard():
    s = db_stats()
    recent = list_operations(limit=20)
    return render_template('dashboard.html', title='لوحة التحكم', header='لوحة التحكم', subtitle='ملخص سريع للعمليات', active='dashboard', stats=s, recent=recent)


@app.route('/posts-hub')
@login_required
def posts_hub():
    return render_template('posts_hub.html', title='المنشورات', header='المنشورات', subtitle='نشر وعرض وحذف التغريدات', active='posts_hub')


@app.route('/like-hub')
@login_required
def like_hub():
    return render_template('like_hub.html', title='الإعجاب', header='الإعجاب', subtitle='إعجاب والتراجع عن الإعجاب', active='like_hub')


@app.route('/repost-hub')
@login_required
def repost_hub():
    return render_template('repost_hub.html', title='إعادة النشر', header='إعادة النشر', subtitle='إعادة النشر والتراجع عنها', active='repost_hub')


@app.route('/bookmark-hub')
@login_required
def bookmark_hub():
    return render_template('bookmark_hub.html', title='البوك مارك', header='البوك مارك', subtitle='بوك مارك والتراجع عنه', active='bookmark_hub')


@app.route('/follow-hub')
@login_required
def follow_hub():
    return render_template('follow_hub.html', title='المتابعة', header='المتابعة', subtitle='متابعة وإلغاء المتابعة', active='follow_hub')


@app.route('/system-test')
@login_required
def system_test_page():
    cookies = list_cookies()
    api_token = os.getenv("XSUITE_API_TOKENS", "").split(",")[0].strip()
    return render_template('system_test.html', title='اختبار النظام', header='اختبار النظام', subtitle='اختبار جميع عمليات API', active='system_test', cookies=cookies, api_token=api_token)


@app.route('/cookies', methods=['GET', 'POST'])
@login_required
def cookies_page():
    if request.method == 'POST':
        label = safe_label(request.form.get('label', ''))
        f = request.files.get('file')
        if not label:
            flash('اكتب اسم الحساب', 'error')
            return redirect(url_for('cookies_page'))
        if not f or not f.filename:
            flash('ارفع ملف JSON', 'error')
            return redirect(url_for('cookies_page'))
        
        # قراءة وتحويل الكوكيز للصيغة الرسمية
        try:
            raw_data = json.load(f)
            normalized_data = normalize_cookies(raw_data)
            
            if not normalized_data.get("cookies"):
                flash('ملف الكوكيز فارغ أو غير صالح', 'error')
                return redirect(url_for('cookies_page'))
            
            # حفظ الكوكيز بالصيغة الرسمية
            dst = COOKIES_DIR / f"{label}.json"
            from app.aeos.security.sealed import save_browser_state
            save_browser_state(dst, normalized_data)
            
            upsert_cookie(label, dst.name)
            log_operation('cookie_upload', label, 'success', f'تم حفظ الكوكيز بالصيغة الرسمية: {dst.name} ({len(normalized_data["cookies"])} كوكيز)')
            flash(f'تم حفظ الكوكيز ✅ ({len(normalized_data["cookies"])} كوكيز)', 'success')
        except json.JSONDecodeError:
            flash('ملف JSON غير صالح', 'error')
            return redirect(url_for('cookies_page'))
        except Exception as e:
            flash(f'خطأ في معالجة الكوكيز: {e}', 'error')
            return redirect(url_for('cookies_page'))
        
        return redirect(url_for('cookies_page'))

    cookies = list_cookies()
    return render_template('cookies.html', title='الكوكيز', header='إدارة الكوكيز', subtitle='إضافة/حذف الحسابات', active='cookies', cookies=cookies)


@app.route('/cookies/<int:cookie_id>/delete', methods=['POST'])
@login_required
def cookie_delete(cookie_id: int):
    c = get_cookie_by_id(cookie_id)
    if not c:
        flash('الحساب غير موجود', 'error')
        return redirect(url_for('cookies_page'))

    deleted = delete_cookie(cookie_id)
    try:
        (COOKIES_DIR / deleted['filename']).unlink(missing_ok=True)
    except Exception:
        pass
    log_operation('cookie_delete', deleted.get('label'), 'success', f"تم حذف {deleted.get('filename')}")
    flash('تم حذف الحساب ✅', 'success')
    return redirect(url_for('cookies_page'))


@app.route('/x-login', methods=['GET', 'POST'])
@login_required
def login_page():
    if request.method == 'GET':
        return render_template('x_login.html', title='رفع كوكيز X', header='رفع كوكيز X', subtitle='رفع ملف كوكيز وحفظه باسم الحساب', active='login')

    # رفع ملف كوكيز
    f = request.files.get('cookie_file')
    label = safe_label(request.form.get('label', '') or '')

    if not f or not f.filename:
        flash('ارفق ملف كوكيز (JSON)', 'error')
        return redirect(url_for('login_page'))

    try:
        content = f.read().decode('utf-8')
        cookies_data = json.loads(content)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        flash(f'ملف الكوكيز غير صالح: {e}', 'error')
        return redirect(url_for('login_page'))

    # تحديد اسم الحساب
    if not label:
        label = safe_label(Path(f.filename).stem)
    if not label:
        flash('اسم الحساب فارغ', 'error')
        return redirect(url_for('login_page'))

    op_id = log_operation('upload_cookies', label, 'pending', 'بدأ رفع ملف كوكيز')

    try:
        playwright_data = normalize_cookies(cookies_data)

        # التحقق من وجود auth_token
        cookie_names = {c['name'] for c in playwright_data.get('cookies', [])}
        if 'auth_token' not in cookie_names:
            flash('ملف الكوكيز لا يحتوي على auth_token', 'error')
            return redirect(url_for('login_page'))

        dst = COOKIES_DIR / f"{label}.json"
        from app.aeos.security.sealed import save_browser_state
        save_browser_state(dst, playwright_data)

        upsert_cookie(label, dst.name)
        log_operation('upload_cookies', label, 'success', f'تم حفظ الكوكيز: {dst.name}')
        flash(f'تم حفظ كوكيز الحساب {label} بنجاح ✅', 'success')
        return redirect(url_for('cookies_page'))
    except Exception as e:
        log_operation('upload_cookies', label, 'error', f'فشل حفظ الكوكيز: {e}')
        flash(f'فشل حفظ الكوكيز: {e}', 'error')
        return redirect(url_for('login_page'))


@app.route('/x-login-bulk', methods=['POST'])
@login_required
def login_bulk_page():
    """تسجيل الدخول الجماعي معطّل"""
    flash('تسجيل الدخول الجماعي معطّل. يرجى رفع ملف كوكيز لكل حساب على حدة.', 'error')
    return redirect(url_for('login_page'))


@app.route('/x-login-bulk-status/<task_id>')
@login_required
def login_bulk_status(task_id):
    """حالة مهمة تسجيل الدخول الجماعي"""
    task = bulk_login_tasks.get(task_id)
    if not task:
        return jsonify({"error": "Task not found"}), 404
    return jsonify(task)


@app.route('/post', methods=['GET', 'POST'])
@login_required
def post_page():
    cookies = list_cookies()
    if request.method == 'GET':
        return render_template('post.html', title='نشر منشور', header='نشر منشور', subtitle='اختر حساب ثم انشر', active='post', cookies=cookies)

    cookie_label = (request.form.get('cookie_label') or '').strip()
    text = (request.form.get('text') or '').strip()
    headless = (request.form.get('headless') == '1')
    media_url = (request.form.get('media_url') or '').strip()
    media_file = request.files.get('media_file')

    if not cookie_label:
        flash('اختر حساب', 'error')
        return redirect(url_for('post_page'))
    if not text:
        flash('اكتب نص المنشور', 'error')
        return redirect(url_for('post_page'))

    c = get_cookie_by_label(cookie_label)
    if not c:
        flash('هذا الحساب غير موجود', 'error')
        return redirect(url_for('post_page'))

    storage_state_path = str(COOKIES_DIR / c['filename'])

    with tempfile.TemporaryDirectory() as tmp:
        media_path = None
        if media_file and media_file.filename:
            media_path = upload_path(tmp, media_file.filename)
            media_file.save(media_path)
        elif media_url and is_url(media_url):
            try:
                media_path = download_to_temp(media_url, tmp, cookie_label)
            except Exception as e:
                flash(f'فشل تنزيل الميديا: {e}', 'error')
                return redirect(url_for('post_page'))

        try:
            tweet_url = post_to_x(storage_state_path=storage_state_path, text=text, media_path=media_path, headless=headless)
            log_operation('post', cookie_label, 'success', 'تمت محاولة النشر ✅', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
            if tweet_url:
                save_tweet(cookie_label, tweet_url, text)
                flash(f'تم النشر بنجاح ✅ - الرابط: {tweet_url}', 'success')
            else:
                flash('تمت محاولة النشر ✅ (لم يتم الحصول على الرابط)', 'success')
        except Exception as e:
            log_operation('post', cookie_label, 'error', f'فشل النشر: {e}', meta_json=json.dumps({'headless': headless}, ensure_ascii=False))
            flash(f'فشل النشر: {e}', 'error')

    return redirect(url_for('post_page'))


@app.route('/profile', methods=['GET', 'POST'])
@login_required
def profile_page():
    cookies = list_cookies()
    if request.method == 'GET':
        return render_template('profile.html', title='تعديل بروفايل', header='تعديل بروفايل', subtitle='اختر حساب ثم عدّل البيانات', active='profile', cookies=cookies)

    cookie_label = (request.form.get('cookie_label') or '').strip()
    c = get_cookie_by_label(cookie_label)
    if not c:
        flash('اختر حساب صحيح', 'error')
        return redirect(url_for('profile_page'))

    name = (request.form.get('name') or '').strip()
    bio = (request.form.get('bio') or '').strip()
    location = (request.form.get('location') or '').strip()
    website = (request.form.get('website') or '').strip()
    headless = (request.form.get('headless') == '1')

    avatar_url = (request.form.get('avatar_url') or '').strip()
    banner_url = (request.form.get('banner_url') or '').strip()
    avatar_file = request.files.get('avatar_file')
    banner_file = request.files.get('banner_file')

    storage_state_path = str(COOKIES_DIR / c['filename'])

    with tempfile.TemporaryDirectory() as tmp:
        avatar_path = None
        banner_path = None
        try:
            if avatar_file and avatar_file.filename:
                avatar_path = upload_path(tmp, avatar_file.filename)
                avatar_file.save(avatar_path)
            elif avatar_url and is_url(avatar_url):
                avatar_path = download_to_temp(avatar_url, tmp, cookie_label)

            if banner_file and banner_file.filename:
                banner_path = upload_path(tmp, banner_file.filename)
                banner_file.save(banner_path)
            elif banner_url and is_url(banner_url):
                banner_path = download_to_temp(banner_url, tmp, cookie_label)

            update_profile_on_x(
                storage_state_path=storage_state_path,
                name=name,
                bio=bio,
                location=location,
                website=website,
                avatar_path=avatar_path,
                banner_path=banner_path,
                headless=headless,
            )
            log_operation('profile', cookie_label, 'success', 'تم تعديل البروفايل (أو تمت المحاولة) ✅', meta_json=json.dumps({'headless': headless}, ensure_ascii=False))
            flash('تمت محاولة تعديل البروفايل ✅', 'success')
        except Exception as e:
            log_operation('profile', cookie_label, 'error', f'فشل تعديل البروفايل: {e}', meta_json=json.dumps({'headless': headless}, ensure_ascii=False))
            flash(f'فشل تعديل البروفايل: {e}', 'error')

    return redirect(url_for('profile_page'))


@app.route('/repost', methods=['GET', 'POST'])
@login_required
def repost_page():
    cookies = list_cookies()
    if request.method == 'GET':
        return render_template('repost.html', title='إعادة النشر', header='إعادة النشر', subtitle='اختر حساب ثم ضع رابط التغريدة', active='repost', cookies=cookies)

    cookie_label = (request.form.get('cookie_label') or '').strip()
    tweet_url = (request.form.get('tweet_url') or '').strip()
    headless = (request.form.get('headless') == '1')

    if not cookie_label or not tweet_url:
        flash('اختر حساب + ضع رابط التغريدة', 'error')
        return redirect(url_for('repost_page'))

    c = get_cookie_by_label(cookie_label)
    if not c:
        flash('هذا الحساب غير موجود', 'error')
        return redirect(url_for('repost_page'))

    storage_state_path = str(COOKIES_DIR / c['filename'])
    try:
        repost_tweet(storage_state_path=storage_state_path, tweet_url=tweet_url, headless=headless, wait_after_ms=5000)
        log_operation('repost', cookie_label, 'success', 'تمت محاولة إعادة النشر ✅', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
        flash('تمت محاولة إعادة النشر ✅', 'success')
    except Exception as e:
        log_operation('repost', cookie_label, 'error', f'فشل إعادة النشر: {e}', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
        flash(f'فشل إعادة النشر: {e}', 'error')

    return redirect(url_for('repost_page'))


@app.route('/like', methods=['GET', 'POST'])
@login_required
def like_page():
    cookies = list_cookies()
    if request.method == 'GET':
        return render_template('like.html', title='إعجاب', header='إعجاب', subtitle='اختر حساب ثم ضع رابط التغريدة', active='like', cookies=cookies)

    cookie_label = (request.form.get('cookie_label') or '').strip()
    tweet_url = (request.form.get('tweet_url') or '').strip()
    headless = (request.form.get('headless') == '1')

    if not cookie_label or not tweet_url:
        flash('اختر حساب + ضع رابط التغريدة', 'error')
        return redirect(url_for('like_page'))

    c = get_cookie_by_label(cookie_label)
    if not c:
        flash('هذا الحساب غير موجود', 'error')
        return redirect(url_for('like_page'))

    storage_state_path = str(COOKIES_DIR / c['filename'])
    try:
        like_tweet(storage_state_path=storage_state_path, tweet_url=tweet_url, headless=headless, wait_after_ms=2000)
        log_operation('like', cookie_label, 'success', 'تمت محاولة الإعجاب ✅', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
        flash('تمت محاولة الإعجاب ✅', 'success')
    except Exception as e:
        log_operation('like', cookie_label, 'error', f'فشل الإعجاب: {e}', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
        flash(f'فشل الإعجاب: {e}', 'error')

    return redirect(url_for('like_page'))


@app.route('/reply', methods=['GET', 'POST'])
@login_required
def reply_page():
    cookies = list_cookies()
    if request.method == 'GET':
        return render_template('reply.html', title='رد', header='رد', subtitle='اختر حساب ثم ضع رابط التغريدة ونص الرد', active='reply', cookies=cookies)

    cookie_label = (request.form.get('cookie_label') or '').strip()
    tweet_url = (request.form.get('tweet_url') or '').strip()
    reply_text = (request.form.get('reply_text') or '').strip()
    headless = (request.form.get('headless') == '1')

    if not cookie_label or not tweet_url or not reply_text:
        flash('اختر حساب + ضع رابط التغريدة + اكتب الرد', 'error')
        return redirect(url_for('reply_page'))

    c = get_cookie_by_label(cookie_label)
    if not c:
        flash('هذا الحساب غير موجود', 'error')
        return redirect(url_for('reply_page'))

    storage_state_path = str(COOKIES_DIR / c['filename'])
    try:
        reply_to_tweet(storage_state_path=storage_state_path, tweet_url=tweet_url, reply_text=reply_text, headless=headless, wait_after_ms=5000)
        log_operation('reply', cookie_label, 'success', 'تمت محاولة الرد ✅', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
        flash('تمت محاولة الرد ✅', 'success')
    except Exception as e:
        log_operation('reply', cookie_label, 'error', f'فشل الرد: {e}', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
        flash(f'فشل الرد: {e}', 'error')

    return redirect(url_for('reply_page'))




@app.route('/bookmark', methods=['GET', 'POST'])
@login_required
def bookmark_page():
    cookies = list_cookies()
    if request.method == 'GET':
        return render_template('bookmark.html', title='بوك مارك', header='بوك مارك', subtitle='اختر حساب ثم ضع رابط التغريدة', active='bookmark', cookies=cookies)

    cookie_label = (request.form.get('cookie_label') or '').strip()
    tweet_url = (request.form.get('tweet_url') or '').strip()
    headless = (request.form.get('headless') == '1')

    if not cookie_label or not tweet_url:
        flash('اختر حساب + ضع رابط التغريدة', 'error')
        return redirect(url_for('bookmark_page'))

    c = get_cookie_by_label(cookie_label)
    if not c:
        flash('هذا الحساب غير موجود', 'error')
        return redirect(url_for('bookmark_page'))

    storage_state_path = str(COOKIES_DIR / c['filename'])
    try:
        bookmark_tweet(storage_state_path=storage_state_path, tweet_url=tweet_url, headless=headless, wait_after_ms=2000)
        log_operation('bookmark', cookie_label, 'success', 'تمت محاولة البوك مارك ✅', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
        flash('تمت محاولة البوك مارك ✅', 'success')
    except Exception as e:
        log_operation('bookmark', cookie_label, 'error', f'فشل البوك مارك: {e}', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
        flash(f'فشل البوك مارك: {e}', 'error')

    return redirect(url_for('bookmark_page'))


@app.route('/undo-repost', methods=['GET', 'POST'])
@login_required
def undo_repost_page():
    cookies = list_cookies()
    if request.method == 'GET':
        return render_template('undo_repost.html', title='التراجع عن إعادة النشر', header='التراجع عن إعادة النشر', subtitle='اختر حساب ثم ضع رابط التغريدة', active='undo_repost', cookies=cookies)

    cookie_label = (request.form.get('cookie_label') or '').strip()
    tweet_url = (request.form.get('tweet_url') or '').strip()
    headless = (request.form.get('headless') == '1')

    if not cookie_label or not tweet_url:
        flash('اختر حساب + ضع رابط التغريدة', 'error')
        return redirect(url_for('undo_repost_page'))

    c = get_cookie_by_label(cookie_label)
    if not c:
        flash('هذا الحساب غير موجود', 'error')
        return redirect(url_for('undo_repost_page'))

    storage_state_path = str(COOKIES_DIR / c['filename'])
    try:
        undo_repost_tweet(storage_state_path=storage_state_path, tweet_url=tweet_url, headless=headless, wait_after_ms=2000)
        log_operation('undo_repost', cookie_label, 'success', 'تم التراجع عن إعادة النشر ✅', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
        flash('تم التراجع عن إعادة النشر ✅', 'success')
    except Exception as e:
        log_operation('undo_repost', cookie_label, 'error', f'فشل التراجع عن إعادة النشر: {e}', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
        flash(f'فشل التراجع عن إعادة النشر: {e}', 'error')

    return redirect(url_for('undo_repost_page'))


@app.route('/undo-like', methods=['GET', 'POST'])
@login_required
def undo_like_page():
    cookies = list_cookies()
    if request.method == 'GET':
        return render_template('undo_like.html', title='التراجع عن الإعجاب', header='التراجع عن الإعجاب', subtitle='اختر حساب ثم ضع رابط التغريدة', active='undo_like', cookies=cookies)

    cookie_label = (request.form.get('cookie_label') or '').strip()
    tweet_url = (request.form.get('tweet_url') or '').strip()
    headless = (request.form.get('headless') == '1')

    if not cookie_label or not tweet_url:
        flash('اختر حساب + ضع رابط التغريدة', 'error')
        return redirect(url_for('undo_like_page'))

    c = get_cookie_by_label(cookie_label)
    if not c:
        flash('هذا الحساب غير موجود', 'error')
        return redirect(url_for('undo_like_page'))

    storage_state_path = str(COOKIES_DIR / c['filename'])
    try:
        undo_like_tweet(storage_state_path=storage_state_path, tweet_url=tweet_url, headless=headless, wait_after_ms=2000)
        log_operation('undo_like', cookie_label, 'success', 'تم التراجع عن الإعجاب ✅', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
        flash('تم التراجع عن الإعجاب ✅', 'success')
    except Exception as e:
        log_operation('undo_like', cookie_label, 'error', f'فشل التراجع عن الإعجاب: {e}', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
        flash(f'فشل التراجع عن الإعجاب: {e}', 'error')

    return redirect(url_for('undo_like_page'))


@app.route('/undo-bookmark', methods=['GET', 'POST'])
@login_required
def undo_bookmark_page():
    cookies = list_cookies()
    if request.method == 'GET':
        return render_template('undo_bookmark.html', title='التراجع عن البوك مارك', header='التراجع عن البوك مارك', subtitle='اختر حساب ثم ضع رابط التغريدة', active='undo_bookmark', cookies=cookies)

    cookie_label = (request.form.get('cookie_label') or '').strip()
    tweet_url = (request.form.get('tweet_url') or '').strip()
    headless = (request.form.get('headless') == '1')

    if not cookie_label or not tweet_url:
        flash('اختر حساب + ضع رابط التغريدة', 'error')
        return redirect(url_for('undo_bookmark_page'))

    c = get_cookie_by_label(cookie_label)
    if not c:
        flash('هذا الحساب غير موجود', 'error')
        return redirect(url_for('undo_bookmark_page'))

    storage_state_path = str(COOKIES_DIR / c['filename'])
    try:
        undo_bookmark_tweet(storage_state_path=storage_state_path, tweet_url=tweet_url, headless=headless, wait_after_ms=2000)
        log_operation('undo_bookmark', cookie_label, 'success', 'تم التراجع عن البوك مارك ✅', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
        flash('تم التراجع عن البوك مارك ✅', 'success')
    except Exception as e:
        log_operation('undo_bookmark', cookie_label, 'error', f'فشل التراجع عن البوك مارك: {e}', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
        flash(f'فشل التراجع عن البوك مارك: {e}', 'error')

    return redirect(url_for('undo_bookmark_page'))


@app.route('/quote', methods=['GET', 'POST'])
@login_required
def quote_page():
    cookies = list_cookies()
    if request.method == 'GET':
        return render_template('quote.html', title='اقتباس مع نشر', header='اقتباس مع نشر', subtitle='اختر حساب ثم ضع رابط التغريدة + نص الاقتباس', active='quote', cookies=cookies)

    cookie_label = (request.form.get('cookie_label') or '').strip()
    tweet_url = (request.form.get('tweet_url') or '').strip()
    text = (request.form.get('text') or '').strip()
    headless = (request.form.get('headless') == '1')
    media_url = (request.form.get('media_url') or '').strip()
    media_file = request.files.get('media_file')

    if not cookie_label or not tweet_url or not text:
        flash('اختر حساب + ضع رابط التغريدة + اكتب نص الاقتباس', 'error')
        return redirect(url_for('quote_page'))

    c = get_cookie_by_label(cookie_label)
    if not c:
        flash('هذا الحساب غير موجود', 'error')
        return redirect(url_for('quote_page'))

    storage_state_path = str(COOKIES_DIR / c['filename'])

    with tempfile.TemporaryDirectory() as tmp:
        media_path = None
        if media_file and media_file.filename:
            media_path = upload_path(tmp, media_file.filename)
            media_file.save(media_path)
        elif media_url and is_url(media_url):
            try:
                media_path = download_to_temp(media_url, tmp, cookie_label)
            except Exception as e:
                flash(f'فشل تنزيل الميديا: {e}', 'error')
                return redirect(url_for('quote_page'))

        try:
            quote_tweet(storage_state_path=storage_state_path, tweet_url=tweet_url, text=text, headless=headless, media_path=media_path, wait_after_ms=5000)
            log_operation('quote', cookie_label, 'success', 'تمت محاولة الاقتباس ✅', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
            flash('تمت محاولة الاقتباس ✅', 'success')
        except Exception as e:
            log_operation('quote', cookie_label, 'error', f'فشل الاقتباس: {e}', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
            flash(f'فشل الاقتباس: {e}', 'error')

    return redirect(url_for('quote_page'))


@app.route('/share', methods=['GET', 'POST'])
@login_required
def share_page():
    cookies = list_cookies()
    if request.method == 'GET':
        return render_template('share.html', title='مشاركة', header='مشاركة', subtitle='اختر حساب ثم ضع رابط التغريدة (سيتم نسخ الرابط)', active='share', cookies=cookies)

    cookie_label = (request.form.get('cookie_label') or '').strip()
    tweet_url = (request.form.get('tweet_url') or '').strip()
    headless = (request.form.get('headless') == '1')

    if not cookie_label or not tweet_url:
        flash('اختر حساب + ضع رابط التغريدة', 'error')
        return redirect(url_for('share_page'))

    c = get_cookie_by_label(cookie_label)
    if not c:
        flash('هذا الحساب غير موجود', 'error')
        return redirect(url_for('share_page'))

    storage_state_path = str(COOKIES_DIR / c['filename'])
    try:
        share_copy_link(storage_state_path=storage_state_path, tweet_url=tweet_url, headless=headless, wait_after_ms=2000)
        log_operation('share', cookie_label, 'success', 'تمت محاولة المشاركة (نسخ الرابط) ✅', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
        flash('تمت محاولة المشاركة (نسخ الرابط) ✅', 'success')
    except Exception as e:
        log_operation('share', cookie_label, 'error', f'فشل المشاركة: {e}', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
        flash(f'فشل المشاركة: {e}', 'error')

    return redirect(url_for('share_page'))



@app.route('/logs')
@login_required
def logs_page():
    rows = list_operations(limit=200)
    return render_template('logs.html', title='السجل', header='سجل العمليات', subtitle='آخر 200 عملية', active='logs', rows=rows)


@app.route('/api')
@login_required
def api_docs():
    return render_template('api.html', title='API', header='API', subtitle='توثيق سريع', active='')


# =====================
# API
# =====================
@app.route('/api/health', methods=['GET'])
def api_health():
    return jsonify({'status': 'healthy', 'service': 'X Suite', 'version': '1.0'}), 200


@app.route('/api/browser-pool', methods=['GET'])
@require_api_token
def api_browser_pool():
    """مجمّع المتصفحات: المتصفحات والسياقات النشطة، الذاكرة، الأعطال، p95 التنقّل."""
    from modules.x_captcha import pool_module
    pool = pool_module()
    return jsonify({'success': True, 'enabled': pool.enabled(), 'pool': pool.stats()}), 200


@app.route('/api/cookies', methods=['GET'])
@require_api_token
def api_cookies():
    return jsonify({'success': True, 'cookies': list_cookies()}), 200


@app.route('/api/cookies/upload', methods=['POST'])
@require_api_token
def api_cookie_upload():
    label = safe_label(request.form.get('label', ''))
    f = request.files.get('file')
    if not label:
        return jsonify({'success': False, 'error': 'label required'}), 400
    if not f or not f.filename:
        return jsonify({'success': False, 'error': 'file required'}), 400
    
    # قراءة وتحويل الكوكيز للصيغة الرسمية
    try:
        raw_data = json.load(f)
        normalized_data = normalize_cookies(raw_data)
        
        if not normalized_data.get("cookies"):
            return jsonify({'success': False, 'error': 'ملف الكوكيز فارغ أو غير صالح'}), 400
        
        # حفظ الكوكيز بالصيغة الرسمية
        dst = COOKIES_DIR / f"{label}.json"
        from app.aeos.security.sealed import save_browser_state
        save_browser_state(dst, normalized_data)
        
        upsert_cookie(label, dst.name)
        op_id = log_operation('cookie_upload', label, 'success', f'تم حفظ الكوكيز بالصيغة الرسمية: {dst.name} ({len(normalized_data["cookies"])} كوكيز)')
        return jsonify({'success': True, 'id': op_id, 'label': label, 'filename': dst.name, 'cookies_count': len(normalized_data["cookies"])}), 200
    except json.JSONDecodeError:
        return jsonify({'success': False, 'error': 'ملف JSON غير صالح'}), 400
    except Exception as e:
        return jsonify({'success': False, 'error': f'خطأ في معالجة الكوكيز: {e}'}), 500


@app.route('/api/session/check', methods=['POST'])
@require_api_token
def api_session_check():
    """جلسة حساب X في العملية التي تملك الكوكيز والمتصفح: فحص الملف (بلا قيم سرّية) + دخول حيّ اختياري.
    يستدعيها الـAPI (حاوية بلا كوكيز ولا متصفح) بعد أن تحقّق هو من ملكية الموظف."""
    data = request.get_json(force=True, silent=True) or {}
    label = safe_label(data.get('label') or '')
    if not label:
        return jsonify({'success': False, 'error': 'label required'}), 400
    from app.aeos.services import x_session as XS
    try:
        out = XS.local_check(label, live=bool(data.get('live', True)),
                             lock_timeout=min(float(data.get('lock_timeout') or 25), 120))
    except Exception as e:  # noqa: BLE001
        return jsonify({'success': False, 'error': f'تعذّر فحص الجلسة: {e}'}), 500
    return jsonify({'success': True, **out}), 200


@app.route('/api/mcp/playwright_x', methods=['POST'])
@require_api_token
def api_mcp_playwright_x():
    """قراءات X بكوكيز الحساب (قارئ playwright_x) في العملية التي تملك الكوكيز والمتصفح. يستدعيها الـAPI المفصول
    بعد أن تفحص بوابة الأمان عنده الطلب (المالك، الحساب المرتبط بالموظف، عقد الوسائط)."""
    data = request.get_json(force=True, silent=True) or {}
    label = safe_label(data.get('cookie_label') or '')
    tool = str(data.get('tool') or '')
    if not label or not tool:
        return jsonify({'success': False, 'error': 'tool and cookie_label required'}), 400
    from app.aeos.mcp.base import MCPRequest
    from app.aeos.mcp.catalog import mcp_module
    server = mcp_module('playwright_x', 'server.py').PlaywrightXMCP()
    res = server.call(MCPRequest(str(data.get('employee_id') or ''), tool, dict(data.get('params') or {}),
                                 {'cookie_label': label, 'server': 'playwright_x'}))
    body = json.dumps({'success': res.success, 'data': res.data, 'error': res.error}, ensure_ascii=False, default=str)
    return app.response_class(body, status=200, mimetype='application/json')


@app.route('/api/session/labels', methods=['GET'])
@require_api_token
def api_session_labels():
    """ملفات جلسات X الموجودة (الأسماء والتواريخ فقط) — الـAPI يرشّحها حسب ملكية المستخدم."""
    from app.aeos.services import x_session as XS
    return jsonify({'success': True, 'files': XS.local_files()}), 200


@app.route('/api/session/delete', methods=['POST'])
@require_api_token
def api_session_delete():
    """حذف ملف جلسة حساب (بعد تحقّق الـAPI من الملكية والموافقة)."""
    data = request.get_json(force=True, silent=True) or {}
    label = safe_label(data.get('label') or '')
    if not label:
        return jsonify({'success': False, 'error': 'label required'}), 400
    from app.aeos.services import x_session as XS
    return jsonify({'success': True, 'deleted': XS.local_delete(label)}), 200


@app.route('/api/login', methods=['POST'])
@require_api_token
def api_login():
    data = request.get_json(force=True, silent=True) or {}
    label = safe_label(data.get('label', ''))
    username = (data.get('username') or '').strip()
    password = (data.get('password') or '').strip()
    headless = bool(data.get('headless', False))

    if not label or not username or not password:
        return jsonify({'success': False, 'error': 'label/username/password required'}), 400

    op_id = log_operation('login', label, 'pending', 'بدأت عملية تسجيل الدخول', meta_json=json.dumps({'headless': headless}, ensure_ascii=False))
    try:
        engine = TwitterLoginAdvanced()
        cookie_path = engine.login_twitter(username=username, password=password, cookies_dir=str(COOKIES_DIR), headless=headless)
        dst = COOKIES_DIR / f"{label}.json"
        try:
            if Path(cookie_path).name != dst.name:
                Path(cookie_path).replace(dst)
        except Exception:
            pass
        upsert_cookie(label, dst.name)
        log_operation('login', label, 'success', f'تم حفظ الكوكيز: {dst.name}')
        return jsonify({'success': True, 'task_id': op_id, 'cookie_label': label, 'filename': dst.name}), 200
    except Exception as e:
        log_operation('login', label, 'error', f'فشل تسجيل الدخول: {e}')
        return jsonify({'success': False, 'task_id': op_id, 'error': str(e)}), 500


@app.route('/api/post', methods=['POST'])
@require_api_token
def api_post():
    # supports JSON or multipart
    if request.content_type and 'application/json' in request.content_type:
        data = request.get_json(force=True, silent=True) or {}
        cookie_label = (data.get('cookie_label') or '').strip()
        text = (data.get('text') or '').strip()
        headless = bool(data.get('headless', True))
        media_url = (data.get('media_url') or '').strip()
        if not cookie_label or not text:
            return jsonify({'success': False, 'error': 'cookie_label and text required'}), 400
        c = get_cookie_by_label(cookie_label)
        if not c:
            return jsonify({'success': False, 'error': 'cookie not found'}), 404
        storage_state_path = str(COOKIES_DIR / c['filename'])
        op_id = log_operation('post', cookie_label, 'pending', 'بدأت عملية النشر', meta_json=json.dumps({'headless': headless}, ensure_ascii=False))
        with tempfile.TemporaryDirectory() as tmp:
            media_path = None
            if media_url and is_url(media_url):
                try:
                    media_path = download_to_temp(media_url, tmp, cookie_label)
                except Exception as e:
                    log_operation('post', cookie_label, 'error', f'فشل تنزيل الميديا: {e}')
                    return jsonify({'success': False, 'task_id': op_id, 'error': f'فشل تنزيل الميديا: {e}'}), 400
            try:
                tweet_url = post_to_x(storage_state_path, text, media_path, headless=headless)
                log_operation('post', cookie_label, 'success', 'تم النشر ✅', meta_json=json.dumps({'tweet_url': tweet_url}, ensure_ascii=False))
                if tweet_url:
                    save_tweet(cookie_label, tweet_url, text)
                return jsonify({'success': True, 'task_id': op_id, 'message': 'تم النشر ✅', 'tweet_url': tweet_url}), 200
            except Exception as e:
                log_operation('post', cookie_label, 'error', f'فشل النشر: {e}')
                return jsonify({'success': False, 'task_id': op_id, 'error': str(e)}), 500

    # multipart
    cookie_label = (request.form.get('cookie_label') or '').strip()
    text = (request.form.get('text') or '').strip()
    headless = (request.form.get('headless') == '1')
    media_url = (request.form.get('media_url') or '').strip()
    media_file = request.files.get('media_file')

    if not cookie_label or not text:
        return jsonify({'success': False, 'error': 'cookie_label and text required'}), 400
    c = get_cookie_by_label(cookie_label)
    if not c:
        return jsonify({'success': False, 'error': 'cookie not found'}), 404
    storage_state_path = str(COOKIES_DIR / c['filename'])

    op_id = log_operation('post', cookie_label, 'pending', 'بدأت عملية النشر', meta_json=json.dumps({'headless': headless}, ensure_ascii=False))

    with tempfile.TemporaryDirectory() as tmp:
        media_path = None
        if media_file and media_file.filename:
            media_path = upload_path(tmp, media_file.filename)
            media_file.save(media_path)
        elif media_url and is_url(media_url):
            try:
                media_path = download_to_temp(media_url, tmp, cookie_label)
            except Exception as e:
                log_operation('post', cookie_label, 'error', f'فشل تنزيل الميديا: {e}')
                return jsonify({'success': False, 'task_id': op_id, 'error': f'فشل تنزيل الميديا: {e}'}), 400

        try:
            tweet_url = post_to_x(storage_state_path, text, media_path, headless=headless)
            log_operation('post', cookie_label, 'success', 'تم النشر ✅', meta_json=json.dumps({'tweet_url': tweet_url}))
            if tweet_url:
                save_tweet(cookie_label, tweet_url, text)
            return jsonify({'success': True, 'task_id': op_id, 'message': 'تم النشر ✅', 'tweet_url': tweet_url}), 200
        except Exception as e:
            log_operation('post', cookie_label, 'error', f'فشل النشر: {e}')
            return jsonify({'success': False, 'task_id': op_id, 'error': str(e)}), 500


@app.route('/api/post-thread', methods=['POST'])
@require_api_token
def api_post_thread():
    """نشر ثريد (سلسلة تغريدات) في جلسة متصفح واحدة.

    الجسم: ``{cookie_label, texts: [..], media_url?, headless?}``
    الميديا — إن وُجدت — تُرفق برأس الثريد. يعيد رابط التغريدة الأولى.
    """
    data = request.get_json(force=True, silent=True) or {}
    cookie_label = (data.get('cookie_label') or '').strip()
    texts = [str(t or '').strip() for t in (data.get('texts') or [])]
    texts = [t for t in texts if t]
    headless = bool(data.get('headless', True))
    media_url = (data.get('media_url') or '').strip()

    if not cookie_label or not texts:
        return jsonify({'success': False, 'error': 'cookie_label and texts required'}), 400
    c = get_cookie_by_label(cookie_label)
    if not c:
        return jsonify({'success': False, 'error': 'cookie not found'}), 404
    storage_state_path = str(COOKIES_DIR / c['filename'])

    op_id = log_operation('post', cookie_label, 'pending',
                          f'بدأ نشر ثريد ({len(texts)} تغريدة)',
                          meta_json=json.dumps({'parts': len(texts)}, ensure_ascii=False))
    with tempfile.TemporaryDirectory() as tmp:
        media_path = None
        if media_url and is_url(media_url):
            try:
                media_path = download_to_temp(media_url, tmp, cookie_label)
            except Exception as e:
                log_operation('post', cookie_label, 'error', f'فشل تنزيل الميديا: {e}')
                media_path = None
        try:
            tweet_url = post_thread_to_x(storage_state_path, texts, media_path,
                                         headless=headless)
            log_operation('post', cookie_label, 'success',
                          f'تم نشر ثريد ({len(texts)} تغريدة) ✅',
                          meta_json=json.dumps({'tweet_url': tweet_url}, ensure_ascii=False))
            if tweet_url:
                save_tweet(cookie_label, tweet_url, texts[0])
            return jsonify({'success': True, 'task_id': op_id, 'message': 'تم نشر الثريد ✅',
                            'tweet_url': tweet_url, 'parts': len(texts)}), 200
        except Exception as e:
            log_operation('post', cookie_label, 'error', f'فشل نشر الثريد: {e}')
            return jsonify({'success': False, 'task_id': op_id, 'error': str(e)}), 500


@app.route('/api/profile/update', methods=['POST'])
@require_api_token
def api_profile_update():
    # يدعم multipart (files/form) أو JSON
    if request.is_json:
        data = request.get_json(force=True, silent=True) or {}
        cookie_label = (data.get('cookie_label') or '').strip()
        name = (data.get('name') or '').strip()
        bio = (data.get('bio') or '').strip()
        location = (data.get('location') or '').strip()
        website = (data.get('website') or '').strip()
        headless = bool(data.get('headless', True))
        avatar_url = (data.get('avatar_url') or '').strip()
        banner_url = (data.get('banner_url') or '').strip()
        avatar_file = None
        banner_file = None
    else:
        cookie_label = (request.form.get('cookie_label') or '').strip()
        name = (request.form.get('name') or '').strip()
        bio = (request.form.get('bio') or '').strip()
        location = (request.form.get('location') or '').strip()
        website = (request.form.get('website') or '').strip()
        headless = (request.form.get('headless') == '1')
        avatar_url = (request.form.get('avatar_url') or '').strip()
        banner_url = (request.form.get('banner_url') or '').strip()
        avatar_file = request.files.get('avatar_file')
        banner_file = request.files.get('banner_file')
    c = get_cookie_by_label(cookie_label)
    if not c:
        return jsonify({'success': False, 'error': 'cookie not found'}), 404

    # (تم تعريف الحقول أعلاه حسب نوع الطلب)

    storage_state_path = str(COOKIES_DIR / c['filename'])
    op_id = log_operation('profile', cookie_label, 'pending', 'بدأت عملية تعديل البروفايل', meta_json=json.dumps({'headless': headless}, ensure_ascii=False))

    with tempfile.TemporaryDirectory() as tmp:
        avatar_path = None
        banner_path = None
        try:
            if avatar_file and avatar_file.filename:
                avatar_path = upload_path(tmp, avatar_file.filename)
                avatar_file.save(avatar_path)
            elif avatar_url and is_url(avatar_url):
                avatar_path = download_to_temp(avatar_url, tmp, cookie_label)

            if banner_file and banner_file.filename:
                banner_path = upload_path(tmp, banner_file.filename)
                banner_file.save(banner_path)
            elif banner_url and is_url(banner_url):
                banner_path = download_to_temp(banner_url, tmp, cookie_label)

            media = update_profile_on_x(
                storage_state_path=storage_state_path,
                name=name,
                bio=bio,
                location=location,
                website=website,
                avatar_path=avatar_path,
                banner_path=banner_path,
                headless=headless,
            ) or {}
            log_operation('profile', cookie_label, 'success', 'تم تعديل البروفايل والتحقق من حفظه ✅',
                          meta_json=json.dumps({'media': media}, ensure_ascii=False))
            return jsonify({'success': True, 'task_id': op_id, 'message': 'تم تعديل البروفايل والتحقق من حفظه ✅',
                            'media': media}), 200
        except Exception as e:
            log_operation('profile', cookie_label, 'error', f'فشل تعديل البروفايل: {e}')
            return jsonify({'success': False, 'task_id': op_id, 'error': str(e)}), 500


@app.route('/api/repost', methods=['POST'])
@require_api_token
def api_repost():
    data = request.get_json(force=True, silent=True) or {}
    cookie_label = (data.get('cookie_label') or '').strip()
    tweet_url = (data.get('tweet_url') or '').strip()
    headless = bool(data.get('headless', True))
    wait_after_ms = int(data.get('wait_after_ms') or 5000)

    if not cookie_label or not tweet_url:
        return jsonify({'success': False, 'error': 'cookie_label and tweet_url required'}), 400

    c = get_cookie_by_label(cookie_label)
    if not c:
        return jsonify({'success': False, 'error': 'cookie not found'}), 404

    storage_state_path = str(COOKIES_DIR / c['filename'])
    op_id = log_operation('repost', cookie_label, 'pending', 'بدأت عملية إعادة النشر', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
    try:
        repost_tweet(storage_state_path=storage_state_path, tweet_url=tweet_url, headless=headless, wait_after_ms=wait_after_ms)
        log_operation('repost', cookie_label, 'success', 'تمت محاولة إعادة النشر ✅')
        return jsonify({'success': True, 'task_id': op_id, 'message': 'تمت محاولة إعادة النشر ✅'}), 200
    except Exception as e:
        log_operation('repost', cookie_label, 'error', f'فشل إعادة النشر: {e}')
        return jsonify({'success': False, 'task_id': op_id, 'error': str(e)}), 500


@app.route('/api/like', methods=['POST'])
@require_api_token
def api_like():
    data = request.get_json(force=True, silent=True) or {}
    cookie_label = (data.get('cookie_label') or '').strip()
    tweet_url = (data.get('tweet_url') or '').strip()
    headless = bool(data.get('headless', True))
    wait_after_ms = int(data.get('wait_after_ms') or 2000)

    if not cookie_label or not tweet_url:
        return jsonify({'success': False, 'error': 'cookie_label and tweet_url required'}), 400

    c = get_cookie_by_label(cookie_label)
    if not c:
        return jsonify({'success': False, 'error': 'cookie not found'}), 404

    storage_state_path = str(COOKIES_DIR / c['filename'])
    op_id = log_operation('like', cookie_label, 'pending', 'بدأت عملية الإعجاب', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
    try:
        like_tweet(storage_state_path=storage_state_path, tweet_url=tweet_url, headless=headless, wait_after_ms=wait_after_ms)
        log_operation('like', cookie_label, 'success', 'تمت محاولة الإعجاب ✅')
        return jsonify({'success': True, 'task_id': op_id, 'message': 'تمت محاولة الإعجاب ✅'}), 200
    except Exception as e:
        log_operation('like', cookie_label, 'error', f'فشل الإعجاب: {e}')
        return jsonify({'success': False, 'task_id': op_id, 'error': str(e)}), 500


@app.route('/api/undo-repost', methods=['POST'])
@require_api_token
def api_undo_repost():
    data = request.get_json(force=True, silent=True) or {}
    cookie_label = (data.get('cookie_label') or '').strip()
    tweet_url = (data.get('tweet_url') or '').strip()
    headless = bool(data.get('headless', True))

    if not cookie_label or not tweet_url:
        return jsonify({'success': False, 'error': 'cookie_label and tweet_url required'}), 400

    c = get_cookie_by_label(cookie_label)
    if not c:
        return jsonify({'success': False, 'error': 'cookie not found'}), 404

    storage_state_path = str(COOKIES_DIR / c['filename'])
    op_id = log_operation('undo_repost', cookie_label, 'pending', 'بدأت عملية التراجع عن إعادة النشر', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
    try:
        state = undo_repost_tweet(storage_state_path=storage_state_path, tweet_url=tweet_url, headless=headless, wait_after_ms=2000)
        log_operation('undo_repost', cookie_label, 'success', 'تم التراجع عن إعادة النشر ✅')
        return jsonify({'success': True, 'verified': True, 'already': state == 'already', 'task_id': op_id, 'message': 'تم التراجع عن إعادة النشر ✅'}), 200
    except Exception as e:
        log_operation('undo_repost', cookie_label, 'error', f'فشل التراجع عن إعادة النشر: {e}')
        return jsonify({'success': False, 'task_id': op_id, 'error': str(e)}), 500


@app.route('/api/undo-like', methods=['POST'])
@require_api_token
def api_undo_like():
    data = request.get_json(force=True, silent=True) or {}
    cookie_label = (data.get('cookie_label') or '').strip()
    tweet_url = (data.get('tweet_url') or '').strip()
    headless = bool(data.get('headless', True))

    if not cookie_label or not tweet_url:
        return jsonify({'success': False, 'error': 'cookie_label and tweet_url required'}), 400

    c = get_cookie_by_label(cookie_label)
    if not c:
        return jsonify({'success': False, 'error': 'cookie not found'}), 404

    storage_state_path = str(COOKIES_DIR / c['filename'])
    op_id = log_operation('undo_like', cookie_label, 'pending', 'بدأت عملية التراجع عن الإعجاب', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
    try:
        state = undo_like_tweet(storage_state_path=storage_state_path, tweet_url=tweet_url, headless=headless, wait_after_ms=2000)
        log_operation('undo_like', cookie_label, 'success', 'تم التراجع عن الإعجاب ✅')
        return jsonify({'success': True, 'verified': True, 'already': state == 'already', 'task_id': op_id, 'message': 'تم التراجع عن الإعجاب ✅'}), 200
    except Exception as e:
        log_operation('undo_like', cookie_label, 'error', f'فشل التراجع عن الإعجاب: {e}')
        return jsonify({'success': False, 'task_id': op_id, 'error': str(e)}), 500


@app.route('/api/undo-bookmark', methods=['POST'])
@require_api_token
def api_undo_bookmark():
    data = request.get_json(force=True, silent=True) or {}
    cookie_label = (data.get('cookie_label') or '').strip()
    tweet_url = (data.get('tweet_url') or '').strip()
    headless = bool(data.get('headless', True))

    if not cookie_label or not tweet_url:
        return jsonify({'success': False, 'error': 'cookie_label and tweet_url required'}), 400

    c = get_cookie_by_label(cookie_label)
    if not c:
        return jsonify({'success': False, 'error': 'cookie not found'}), 404

    storage_state_path = str(COOKIES_DIR / c['filename'])
    op_id = log_operation('undo_bookmark', cookie_label, 'pending', 'بدأت عملية التراجع عن البوك مارك', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
    try:
        state = undo_bookmark_tweet(storage_state_path=storage_state_path, tweet_url=tweet_url, headless=headless, wait_after_ms=2000)
        log_operation('undo_bookmark', cookie_label, 'success', 'تم التراجع عن البوك مارك ✅')
        return jsonify({'success': True, 'verified': True, 'already': state == 'already', 'task_id': op_id, 'message': 'تم التراجع عن البوك مارك ✅'}), 200
    except Exception as e:
        log_operation('undo_bookmark', cookie_label, 'error', f'فشل التراجع عن البوك مارك: {e}')
        return jsonify({'success': False, 'task_id': op_id, 'error': str(e)}), 500


@app.route('/api/reply', methods=['POST'])
@require_api_token
def api_reply():
    # supports JSON or multipart
    if request.content_type and 'application/json' in request.content_type:
        data = request.get_json(force=True, silent=True) or {}
        cookie_label = (data.get('cookie_label') or '').strip()
        tweet_url = (data.get('tweet_url') or '').strip()
        reply_text = (data.get('reply_text') or '').strip()
        headless = bool(data.get('headless', True))
        media_url = (data.get('media_url') or '').strip()
        wait_after_ms = int(data.get('wait_after_ms', 5000) or 5000)

        if not cookie_label or not tweet_url or not reply_text:
            return jsonify({'success': False, 'error': 'cookie_label, tweet_url and reply_text required'}), 400
        c = get_cookie_by_label(cookie_label)
        if not c:
            return jsonify({'success': False, 'error': 'cookie not found'}), 404
        storage_state_path = str(COOKIES_DIR / c['filename'])

        op_id = log_operation('reply', cookie_label, 'pending', 'بدأت عملية الرد', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
        with tempfile.TemporaryDirectory() as tmp:
            media_path = None
            if media_url and is_url(media_url):
                try:
                    media_path = download_to_temp(media_url, tmp, cookie_label)
                except Exception as e:
                    log_operation('reply', cookie_label, 'error', f'فشل تنزيل الميديا: {e}')
                    return jsonify({'success': False, 'task_id': op_id, 'error': f'فشل تنزيل الميديا: {e}'}), 400
            try:
                reply_to_tweet(storage_state_path=storage_state_path, tweet_url=tweet_url, reply_text=reply_text, headless=headless, media_path=media_path, wait_after_ms=wait_after_ms)
                log_operation('reply', cookie_label, 'success', 'تم الرد ✅')
                return jsonify({'success': True, 'task_id': op_id, 'message': 'تم الرد ✅'}), 200
            except Exception as e:
                log_operation('reply', cookie_label, 'error', f'فشل الرد: {e}')
                return jsonify({'success': False, 'task_id': op_id, 'error': str(e)}), 500

    # multipart
    cookie_label = (request.form.get('cookie_label') or '').strip()
    tweet_url = (request.form.get('tweet_url') or '').strip()
    reply_text = (request.form.get('reply_text') or '').strip()
    headless = (request.form.get('headless') == '1')
    media_url = (request.form.get('media_url') or '').strip()
    media_file = request.files.get('media_file')
    wait_after_ms = int(request.form.get('wait_after_ms') or 5000)

    if not cookie_label or not tweet_url or not reply_text:
        return jsonify({'success': False, 'error': 'cookie_label, tweet_url and reply_text required'}), 400
    c = get_cookie_by_label(cookie_label)
    if not c:
        return jsonify({'success': False, 'error': 'cookie not found'}), 404
    storage_state_path = str(COOKIES_DIR / c['filename'])

    op_id = log_operation('reply', cookie_label, 'pending', 'بدأت عملية الرد', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))

    with tempfile.TemporaryDirectory() as tmp:
        media_path = None
        if media_file and media_file.filename:
            media_path = upload_path(tmp, media_file.filename)
            media_file.save(media_path)
        elif media_url and is_url(media_url):
            try:
                media_path = download_to_temp(media_url, tmp, cookie_label)
            except Exception as e:
                log_operation('reply', cookie_label, 'error', f'فشل تنزيل الميديا: {e}')
                return jsonify({'success': False, 'task_id': op_id, 'error': f'فشل تنزيل الميديا: {e}'}), 400

        try:
            reply_to_tweet(storage_state_path=storage_state_path, tweet_url=tweet_url, reply_text=reply_text, headless=headless, media_path=media_path, wait_after_ms=wait_after_ms)
            log_operation('reply', cookie_label, 'success', 'تم الرد ✅')
            return jsonify({'success': True, 'task_id': op_id, 'message': 'تم الرد ✅'}), 200
        except Exception as e:
            log_operation('reply', cookie_label, 'error', f'فشل الرد: {e}')
            return jsonify({'success': False, 'task_id': op_id, 'error': str(e)}), 500

@app.route('/api/bookmark', methods=['POST'])
@require_api_token
def api_bookmark():
    data = request.get_json(force=True, silent=True) or {}
    cookie_label = (data.get('cookie_label') or '').strip()
    tweet_url = (data.get('tweet_url') or '').strip()
    headless = bool(data.get('headless', True))
    wait_after_ms = int(data.get('wait_after_ms', 2000) or 2000)

    if not cookie_label or not tweet_url:
        return jsonify({'success': False, 'error': 'cookie_label and tweet_url required'}), 400
    c = get_cookie_by_label(cookie_label)
    if not c:
        return jsonify({'success': False, 'error': 'cookie not found'}), 404

    storage_state_path = str(COOKIES_DIR / c['filename'])
    op_id = log_operation('bookmark', cookie_label, 'pending', 'بدأت عملية البوك مارك', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
    try:
        bookmark_tweet(storage_state_path=storage_state_path, tweet_url=tweet_url, headless=headless, wait_after_ms=wait_after_ms)
        log_operation('bookmark', cookie_label, 'success', 'تمت محاولة البوك مارك ✅')
        return jsonify({'success': True, 'task_id': op_id, 'message': 'تمت محاولة البوك مارك ✅'}), 200
    except Exception as e:
        log_operation('bookmark', cookie_label, 'error', f'فشل البوك مارك: {e}')
        return jsonify({'success': False, 'task_id': op_id, 'error': str(e)}), 500


@app.route('/api/quote', methods=['POST'])
@require_api_token
def api_quote():
    # supports JSON or multipart
    if request.content_type and 'application/json' in request.content_type:
        data = request.get_json(force=True, silent=True) or {}
        cookie_label = (data.get('cookie_label') or '').strip()
        tweet_url = (data.get('tweet_url') or '').strip()
        text = (data.get('text') or '').strip()
        headless = bool(data.get('headless', True))
        media_url = (data.get('media_url') or '').strip()
        wait_after_ms = int(data.get('wait_after_ms', 5000) or 5000)

        if not cookie_label or not tweet_url or not text:
            return jsonify({'success': False, 'error': 'cookie_label, tweet_url and text required'}), 400
        c = get_cookie_by_label(cookie_label)
        if not c:
            return jsonify({'success': False, 'error': 'cookie not found'}), 404
        storage_state_path = str(COOKIES_DIR / c['filename'])

        op_id = log_operation('quote', cookie_label, 'pending', 'بدأت عملية الاقتباس', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
        with tempfile.TemporaryDirectory() as tmp:
            media_path = None
            if media_url and is_url(media_url):
                try:
                    media_path = download_to_temp(media_url, tmp, cookie_label)
                except Exception as e:
                    log_operation('quote', cookie_label, 'error', f'فشل تنزيل الميديا: {e}')
                    return jsonify({'success': False, 'task_id': op_id, 'error': f'فشل تنزيل الميديا: {e}'}), 400
            try:
                quote_tweet(storage_state_path=storage_state_path, tweet_url=tweet_url, text=text, headless=headless, media_path=media_path, wait_after_ms=wait_after_ms)
                log_operation('quote', cookie_label, 'success', 'تمت محاولة الاقتباس ✅')
                return jsonify({'success': True, 'task_id': op_id, 'message': 'تمت محاولة الاقتباس ✅'}), 200
            except Exception as e:
                log_operation('quote', cookie_label, 'error', f'فشل الاقتباس: {e}')
                return jsonify({'success': False, 'task_id': op_id, 'error': str(e)}), 500

    # multipart
    cookie_label = (request.form.get('cookie_label') or '').strip()
    tweet_url = (request.form.get('tweet_url') or '').strip()
    text = (request.form.get('text') or '').strip()
    headless = (request.form.get('headless') == '1')
    media_url = (request.form.get('media_url') or '').strip()
    media_file = request.files.get('media_file')
    wait_after_ms = int(request.form.get('wait_after_ms') or 5000)

    if not cookie_label or not tweet_url or not text:
        return jsonify({'success': False, 'error': 'cookie_label, tweet_url and text required'}), 400
    c = get_cookie_by_label(cookie_label)
    if not c:
        return jsonify({'success': False, 'error': 'cookie not found'}), 404
    storage_state_path = str(COOKIES_DIR / c['filename'])

    op_id = log_operation('quote', cookie_label, 'pending', 'بدأت عملية الاقتباس', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
    with tempfile.TemporaryDirectory() as tmp:
        media_path = None
        if media_file and media_file.filename:
            media_path = upload_path(tmp, media_file.filename)
            media_file.save(media_path)
        elif media_url and is_url(media_url):
            try:
                media_path = download_to_temp(media_url, tmp, cookie_label)
            except Exception as e:
                log_operation('quote', cookie_label, 'error', f'فشل تنزيل الميديا: {e}')
                return jsonify({'success': False, 'task_id': op_id, 'error': f'فشل تنزيل الميديا: {e}'}), 400
        try:
            quote_tweet(storage_state_path=storage_state_path, tweet_url=tweet_url, text=text, headless=headless, media_path=media_path, wait_after_ms=wait_after_ms)
            log_operation('quote', cookie_label, 'success', 'تمت محاولة الاقتباس ✅')
            return jsonify({'success': True, 'task_id': op_id, 'message': 'تمت محاولة الاقتباس ✅'}), 200
        except Exception as e:
            log_operation('quote', cookie_label, 'error', f'فشل الاقتباس: {e}')
            return jsonify({'success': False, 'task_id': op_id, 'error': str(e)}), 500


@app.route('/api/share', methods=['POST'])
@require_api_token
def api_share():
    data = request.get_json(force=True, silent=True) or {}
    cookie_label = (data.get('cookie_label') or '').strip()
    tweet_url = (data.get('tweet_url') or '').strip()
    headless = bool(data.get('headless', True))
    wait_after_ms = int(data.get('wait_after_ms', 2000) or 2000)

    if not cookie_label or not tweet_url:
        return jsonify({'success': False, 'error': 'cookie_label and tweet_url required'}), 400
    c = get_cookie_by_label(cookie_label)
    if not c:
        return jsonify({'success': False, 'error': 'cookie not found'}), 404

    storage_state_path = str(COOKIES_DIR / c['filename'])
    op_id = log_operation('share', cookie_label, 'pending', 'بدأت عملية المشاركة', meta_json=json.dumps({'headless': headless, 'tweet_url': tweet_url}, ensure_ascii=False))
    try:
        share_copy_link(storage_state_path=storage_state_path, tweet_url=tweet_url, headless=headless, wait_after_ms=wait_after_ms)
        log_operation('share', cookie_label, 'success', 'تمت محاولة المشاركة (نسخ الرابط) ✅')
        return jsonify({'success': True, 'task_id': op_id, 'message': 'تمت محاولة المشاركة (نسخ الرابط) ✅'}), 200
    except Exception as e:
        log_operation('share', cookie_label, 'error', f'فشل المشاركة: {e}')
        return jsonify({'success': False, 'task_id': op_id, 'error': str(e)}), 500


@app.route('/api/stats', methods=['GET'])
@require_api_token
def api_stats():
    return jsonify({'success': True, 'stats': db_stats()}), 200


@app.route('/api/logs', methods=['GET'])
@require_api_token
def api_logs():
    limit = int(request.args.get('limit', '100'))
    limit = max(1, min(500, limit))
    return jsonify({'success': True, 'logs': list_operations(limit=limit)}), 200


@app.route('/api/task/<int:task_id>', methods=['GET'])
@require_api_token
def api_task(task_id: int):
    op = get_operation(task_id)
    if not op:
        return jsonify({'success': False, 'error': 'not found'}), 404
    return jsonify({'success': True, 'task': op}), 200



@app.get("/follow")
def follow_page():
    cookies = list_cookies()
    return render_template("follow.html", cookies=cookies, active="follow")


@app.post("/follow")
def follow_page_post():
    cookie_label = request.form.get("cookie_label", "").strip()
    profile_url = request.form.get("profile_url", "").strip()
    headless = request.form.get("headless", "0") == "1"
    wait_after_ms = int(request.form.get("wait_after_ms", "3000") or "3000")

    if not cookie_label or not profile_url:
        return render_template("follow.html", cookies=list_cookies(), active="follow",
                               error="cookie_label and profile_url required")

    cookie_path = cookie_label_to_path(cookie_label)
    if not cookie_path:
        return render_template("follow.html", cookies=list_cookies(), active="follow",
                               error="cookie not found")

    try:
        follow_user(cookie_path, profile_url, headless=headless, wait_after_ms=wait_after_ms)
        db_log_action(cookie_label, "follow", profile_url, True, "")
        return render_template("follow.html", cookies=list_cookies(), active="follow",
                               success="تمت المتابعة بنجاح ✅")
    except Exception as e:
        db_log_action(cookie_label, "follow", profile_url, False, str(e))
        return render_template("follow.html", cookies=list_cookies(), active="follow",
                               error=f"فشل المتابعة: {e}")


@app.get("/unfollow")
def unfollow_page():
    cookies = list_cookies()
    return render_template("unfollow.html", cookies=cookies, active="unfollow")


@app.post("/unfollow")
def unfollow_page_post():
    cookie_label = request.form.get("cookie_label", "").strip()
    profile_url = request.form.get("profile_url", "").strip()
    headless = request.form.get("headless", "0") == "1"
    wait_after_ms = int(request.form.get("wait_after_ms", "3000") or "3000")

    if not cookie_label or not profile_url:
        return render_template("unfollow.html", cookies=list_cookies(), active="unfollow",
                               error="cookie_label and profile_url required")

    cookie_path = cookie_label_to_path(cookie_label)
    if not cookie_path:
        return render_template("unfollow.html", cookies=list_cookies(), active="unfollow",
                               error="cookie not found")

    try:
        unfollow_user(cookie_path, profile_url, headless=headless, wait_after_ms=wait_after_ms)
        db_log_action(cookie_label, "unfollow", profile_url, True, "")
        return render_template("unfollow.html", cookies=list_cookies(), active="unfollow",
                               success="تم إلغاء المتابعة بنجاح ✅")
    except Exception as e:
        db_log_action(cookie_label, "unfollow", profile_url, False, str(e))
        return render_template("unfollow.html", cookies=list_cookies(), active="unfollow",
                               error=f"فشل إلغاء المتابعة: {e}")


@app.post("/api/follow")
@require_api_token
def api_follow():

    payload = request.get_json(silent=True) or {}
    cookie_label = (payload.get("cookie_label") or "").strip()
    profile_url = (payload.get("profile_url") or "").strip()
    headless = bool(payload.get("headless", True))
    wait_after_ms = int(payload.get("wait_after_ms") or 3000)

    if not cookie_label or not profile_url:
        return jsonify({"success": False, "error": "cookie_label and profile_url required"}), 400

    cookie_path = cookie_label_to_path(cookie_label)
    if not cookie_path:
        return jsonify({"success": False, "error": "cookie not found"}), 404

    try:
        state = follow_user(cookie_path, profile_url, headless=headless, wait_after_ms=wait_after_ms)
        db_log_action(cookie_label, "follow", profile_url, True, "")
        return jsonify({"success": True, "verified": True, "already": state == "already"})
    except Exception as e:
        db_log_action(cookie_label, "follow", profile_url, False, str(e))
        return jsonify({"success": False, "error": str(e)}), 500


@app.post("/api/unfollow")
@require_api_token
def api_unfollow():

    payload = request.get_json(silent=True) or {}
    cookie_label = (payload.get("cookie_label") or "").strip()
    profile_url = (payload.get("profile_url") or "").strip()
    headless = bool(payload.get("headless", True))
    wait_after_ms = int(payload.get("wait_after_ms") or 3000)

    if not cookie_label or not profile_url:
        return jsonify({"success": False, "error": "cookie_label and profile_url required"}), 400

    cookie_path = cookie_label_to_path(cookie_label)
    if not cookie_path:
        return jsonify({"success": False, "error": "cookie not found"}), 404

    try:
        state = unfollow_user(cookie_path, profile_url, headless=headless, wait_after_ms=wait_after_ms)
        db_log_action(cookie_label, "unfollow", profile_url, True, "")
        return jsonify({"success": True, "verified": True, "already": state == "already"})
    except Exception as e:
        db_log_action(cookie_label, "unfollow", profile_url, False, str(e))
        return jsonify({"success": False, "error": str(e)}), 500


# =====================
# Tweets Management (Dashboard)
# =====================
@app.route('/tweets')
@login_required
def tweets_page():
    tweets = list_tweets(limit=200)
    cookies = list_cookies()
    return render_template('tweets.html', title='التغريدات', header='إدارة التغريدات', subtitle='عرض وحذف التغريدات المنشورة', active='tweets', tweets=tweets, cookies=cookies)


@app.route('/tweets/<int:tweet_id>/delete', methods=['POST'])
@login_required
def tweet_delete_page(tweet_id: int):
    tweet = get_tweet(tweet_id)
    if not tweet:
        flash('التغريدة غير موجودة', 'error')
        return redirect(url_for('tweets_page'))
    
    cookie_label = tweet['cookie_label']
    tweet_url = tweet['tweet_url']
    headless = (request.form.get('headless') == '1')
    
    c = get_cookie_by_label(cookie_label)
    if not c:
        flash('الحساب غير موجود', 'error')
        return redirect(url_for('tweets_page'))
    
    storage_state_path = str(COOKIES_DIR / c['filename'])
    
    try:
        delete_tweet(storage_state_path, tweet_url, headless=headless)
        delete_tweet_from_db(tweet_id)
        log_operation('delete_tweet', cookie_label, 'success', f'تم حذف التغريدة: {tweet_url}')
        flash('تم حذف التغريدة بنجاح ✅', 'success')
    except Exception as e:
        log_operation('delete_tweet', cookie_label, 'error', f'فشل حذف التغريدة: {e}')
        flash(f'فشل حذف التغريدة: {e}', 'error')
    
    return redirect(url_for('tweets_page'))


@app.route('/delete-tweet', methods=['GET', 'POST'])
@login_required
def delete_tweet_page():
    cookies = list_cookies()
    if request.method == 'GET':
        return render_template('delete_tweet.html', title='حذف تغريدة', header='حذف تغريدة', subtitle='اختر حساب ثم ضع ID التغريدة', active='delete_tweet', cookies=cookies)
    
    cookie_label = (request.form.get('cookie_label') or '').strip()
    tweet_id = (request.form.get('tweet_id') or '').strip()
    headless = (request.form.get('headless') == '1')
    
    if not cookie_label or not tweet_id:
        flash('اختر حساب + ID التغريدة', 'error')
        return redirect(url_for('delete_tweet_page'))
    
    c = get_cookie_by_label(cookie_label)
    if not c:
        flash('هذا الحساب غير موجود', 'error')
        return redirect(url_for('delete_tweet_page'))
    
    storage_state_path = str(COOKIES_DIR / c['filename'])
    
    try:
        delete_tweet_by_id(storage_state_path, tweet_id, headless=headless)
        log_operation('delete_tweet', cookie_label, 'success', f'تم حذف التغريدة: {tweet_id}')
        flash('تم حذف التغريدة بنجاح ✅', 'success')
    except Exception as e:
        log_operation('delete_tweet', cookie_label, 'error', f'فشل حذف التغريدة: {e}')
        flash(f'فشل حذف التغريدة: {e}', 'error')
    
    return redirect(url_for('delete_tweet_page'))


# =====================
# Tweets API
# =====================
@app.route('/api/tweets', methods=['GET'])
@require_api_token
def api_tweets():
    limit = int(request.args.get('limit', '100'))
    limit = max(1, min(500, limit))
    cookie_label = request.args.get('cookie_label', '').strip() or None
    return jsonify({'success': True, 'tweets': list_tweets(limit=limit, cookie_label=cookie_label)}), 200


@app.route('/api/tweets/<int:tweet_id>', methods=['GET'])
@require_api_token
def api_tweet(tweet_id: int):
    tweet = get_tweet(tweet_id)
    if not tweet:
        return jsonify({'success': False, 'error': 'not found'}), 404
    return jsonify({'success': True, 'tweet': tweet}), 200


@app.route('/api/tweets/<int:tweet_id>/delete', methods=['POST'])
@require_api_token
def api_tweet_delete(tweet_id: int):
    data = request.get_json(force=True, silent=True) or {}
    headless = bool(data.get('headless', True))
    
    tweet = get_tweet(tweet_id)
    if not tweet:
        return jsonify({'success': False, 'error': 'tweet not found'}), 404
    
    cookie_label = tweet['cookie_label']
    tweet_url = tweet['tweet_url']
    
    c = get_cookie_by_label(cookie_label)
    if not c:
        return jsonify({'success': False, 'error': 'cookie not found'}), 404
    
    storage_state_path = str(COOKIES_DIR / c['filename'])
    op_id = log_operation('delete_tweet', cookie_label, 'pending', f'بدأت عملية حذف التغريدة: {tweet_url}')
    
    try:
        delete_tweet(storage_state_path, tweet_url, headless=headless)
        delete_tweet_from_db(tweet_id)
        log_operation('delete_tweet', cookie_label, 'success', f'تم حذف التغريدة: {tweet_url}')
        return jsonify({'success': True, 'task_id': op_id, 'message': 'تم حذف التغريدة بنجاح ✅'}), 200
    except Exception as e:
        log_operation('delete_tweet', cookie_label, 'error', f'فشل حذف التغريدة: {e}')
        return jsonify({'success': False, 'task_id': op_id, 'error': str(e)}), 500


@app.route('/api/delete-tweet', methods=['POST'])
@require_api_token
def api_delete_tweet_by_id():
    data = request.get_json(force=True, silent=True) or {}
    cookie_label = (data.get('cookie_label') or '').strip()
    tweet_id = str(data.get('tweet_id') or '').strip()
    expected_handle = (data.get('expected_handle') or '').strip()
    headless = bool(data.get('headless', True))

    if not cookie_label or not tweet_id:
        return jsonify({'success': False, 'error': 'cookie_label and tweet_id required'}), 400
    if not tweet_id.isdigit():
        return jsonify({'success': False, 'error': 'tweet_id must be numeric'}), 400

    c = get_cookie_by_label(cookie_label)
    if not c:
        return jsonify({'success': False, 'error': 'cookie not found'}), 404
    
    storage_state_path = str(COOKIES_DIR / c['filename'])
    op_id = log_operation('delete_tweet', cookie_label, 'pending', f'بدأت عملية حذف التغريدة: {tweet_id}')
    
    try:
        # يرمي عند أي فشل؛ True فقط بعد تأكيد X (ردّ DeleteTweet أو اختفاء التغريدة)
        if not delete_tweet_by_id(storage_state_path, tweet_id, headless=headless,
                                  expected_handle=expected_handle):
            raise RuntimeError('لم يتأكد الحذف')
        log_operation('delete_tweet', cookie_label, 'success', f'تم حذف التغريدة: {tweet_id}')
        return jsonify({'success': True, 'verified': True, 'tweet_id': tweet_id, 'task_id': op_id,
                        'message': 'تم حذف التغريدة بنجاح ✅'}), 200
    except Exception as e:
        log_operation('delete_tweet', cookie_label, 'error', f'فشل حذف التغريدة: {e}')
        return jsonify({'success': False, 'task_id': op_id, 'error': str(e)}), 500


# =====================
# Scheduled Posts API (NEW)
# =====================
from modules.db import (
    insert_scheduled_post,
    get_scheduled_post,
    list_scheduled_posts,
    delete_scheduled_post,
)
from modules.scheduled_publisher import start_worker as start_sched_worker


@app.route('/api/scheduled_post', methods=['POST'])
@require_api_token
def api_schedule_post():
    """جدولة تغريدة لنشر تلقائي في وقت محدد."""
    payload = request.get_json(silent=True) or {}
    event_id = (payload.get('event_id') or '').strip()
    cookie_label = (payload.get('cookie_label') or '').strip()
    content = (payload.get('content') or '').strip()
    run_at = (payload.get('run_at') or '').strip()  # ISO UTC "YYYY-MM-DD HH:MM:SS"
    media_url = payload.get('media_url')
    callback_url = payload.get('callback_url')
    callback_payload = payload.get('callback_payload')
    max_attempts = int(payload.get('max_attempts') or 3)

    if not event_id or not cookie_label or not content or not run_at:
        return jsonify({
            'success': False,
            'error': 'يجب إرسال event_id, cookie_label, content, run_at'
        }), 400

    cookie = get_cookie_by_label(cookie_label)
    if not cookie:
        return jsonify({
            'success': False,
            'error': f"الحساب '{cookie_label}' غير مسجّل"
        }), 404

    if isinstance(callback_payload, (dict, list)):
        callback_payload = json.dumps(callback_payload, ensure_ascii=False)

    try:
        insert_scheduled_post(
            event_id=event_id,
            cookie_label=cookie_label,
            content=content,
            run_at=run_at,
            media_url=media_url,
            callback_url=callback_url,
            callback_payload=callback_payload,
            max_attempts=max_attempts,
        )
        return jsonify({
            'success': True,
            'event_id': event_id,
            'status': 'SCHEDULED',
            'run_at': run_at,
            'message': 'تم جدولة التغريدة بنجاح'
        }), 200
    except Exception as e:
        msg = str(e)
        if 'UNIQUE constraint' in msg:
            return jsonify({'success': False, 'error': f"event_id '{event_id}' موجود مسبقاً"}), 409
        return jsonify({'success': False, 'error': msg}), 500


@app.route('/api/scheduled_post/<event_id>', methods=['GET'])
@require_api_token
def api_get_scheduled_post(event_id):
    post = get_scheduled_post(event_id)
    if not post:
        return jsonify({'success': False, 'error': 'غير موجود'}), 404
    return jsonify({'success': True, 'post': post}), 200


@app.route('/api/scheduled_post/<event_id>', methods=['DELETE'])
@require_api_token
def api_delete_scheduled_post(event_id):
    post = get_scheduled_post(event_id)
    if not post:
        return jsonify({'success': False, 'error': 'غير موجود'}), 404
    if post['status'] in ('PUBLISHING',):
        return jsonify({'success': False, 'error': 'لا يمكن الحذف أثناء النشر'}), 409
    delete_scheduled_post(event_id)
    return jsonify({'success': True, 'event_id': event_id, 'message': 'تم الحذف'}), 200


@app.route('/api/scheduled_posts', methods=['GET'])
@require_api_token
def api_list_scheduled_posts():
    status = request.args.get('status')
    limit = int(request.args.get('limit', 100))
    posts = list_scheduled_posts(status=status, limit=limit)
    return jsonify({'success': True, 'count': len(posts), 'posts': posts}), 200


# تشغيل الـ background worker للجدولة
@app.before_request
def _ensure_scheduler_started():
    """يضمن تشغيل scheduler worker (idempotent — يبدأ مرة واحدة فقط)."""
    if not getattr(app, '_sched_started', False):
        try:
            start_sched_worker()
            app._sched_started = True
        except Exception as e:
            print(f"[X-Server] Failed to start scheduled publisher: {e}")


if __name__ == '__main__':
    port = int(os.getenv('PORT', '5789'))
    debug = os.getenv('FLASK_DEBUG', '0') == '1'
    # شغّل الـ scheduler عند البدء
    try:
        start_sched_worker()
        print('[X-Server] ✅ Scheduled publisher worker started')
    except Exception as e:
        print(f'[X-Server] ⚠️ Failed to start scheduler worker: {e}')
    app.run(host=os.getenv('BIND_HOST', '127.0.0.1'), port=port, debug=debug, use_reloader=False, threaded=True)
