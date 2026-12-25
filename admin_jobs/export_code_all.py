# File: admin_jobs/export_code_all.py
import os
import argparse

def collect_django_files(mode):

    
    max_lines = 10000


    # مسیر ریشه پروژه (یک سطح بالاتر از پوشه admin_jobs)
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    temp_dir = os.path.join(base_dir, 'temp')

    # ایجاد پوشه temp در صورت عدم وجود
    os.makedirs(temp_dir, exist_ok=True)

    # پوشه‌هایی که نباید بررسی شوند
    ignore_dirs = {
        '.git', 'venv', 'env', '.venv', '__pycache__', 'migrations',
        'temp', 'media', '.idea', '.vscode', 'build_release', 'node_modules', 'dist',
        'admin_jobs', 'cache', '.cache', 'locale',
    }

    # در حالت بک‌اند، پوشه frontend هم باید نادیده گرفته شود
    if mode == 'bck':
        ignore_dirs.add('frontend')

    # فایل‌هایی که نباید جمع‌آوری شوند
    ignore_files = {
        '__init__.py',
        'bootstrap.rtl.min.css',
        'persian-datepicker.min.css',
        'alpine.min.js',
        'jquery-3.6.0.min.js',
        'persian-date.min.js',
        'persian-datepicker.min.js',
        'package-lock.json',
    }

    # تعیین پسوندهای مجاز بر اساس پارامتر ورودی
    if mode == 'all':
        target_extensions = ('.py', '.html', '.js', '.css', '.json', '.svelte')
    elif mode == 'frn':
        target_extensions = ('.html', '.js', '.css', '.json', '.svelte')
    elif mode == 'bck':
        target_extensions = ('.py', '.json')
    else:
        print("حالت نامعتبر است! از بین all, frn, bck انتخاب کنید.")
        return

    models_files = []
    other_files = []

    # 1. پیمایش پوشه‌ها و دسته‌بندی مسیر فایل‌ها
    for item in os.listdir(base_dir):
        item_path = os.path.join(base_dir, item)

        # فقط پوشه‌های App را بررسی کن
        if os.path.isdir(item_path) and item not in ignore_dirs:
            
            # پیمایش تمام فایل‌ها و زیرپوشه‌های App
            for root, dirs, files in os.walk(item_path):
                # حذف پوشه‌های ممنوعه از لیست پیمایش
                dirs[:] = [d for d in dirs if d not in ignore_dirs]

                for file in files:
                    # رد کردن فایل‌های استثنا
                    if file in ignore_files:
                        continue

                    file_path = os.path.join(root, file)
                    
                    # جدا کردن models.py از سایر فایل‌ها
                    if file == 'models.py':
                        models_files.append(file_path)
                    elif file.endswith(target_extensions):
                        other_files.append(file_path)

    # ترکیب لیست‌ها: اول مدل‌ها، سپس بقیه فایل‌ها
    all_target_files = models_files + other_files

    if not all_target_files:
        print(f"هیچ فایلی برای حالت '{mode}' یافت نشد.")
        return

    # تنظیمات مربوط به ایجاد فایل‌های خروجی
    file_index = 1
    current_lines = 0

    # نام فایل بر اساس مد انتخابی تغییر می‌کند
    current_out_path = os.path.join(temp_dir, f'code_{mode}_{file_index}.txt')
    out_f = open(current_out_path, 'w', encoding='utf-8')

    # نوشتن متن درخواستی در ابتدای اولین فایل
    init_prompt = f"بعنوان یک کارشناس برنامه نویسی django & Svelte کدهای پروژه تولید من را در 10 پرامپت دریافت و بررسی کن و فعلا کار خاصی نکن تا بعد از آن سوالاتم را بپرسم \n\n"
    out_f.write(init_prompt)
    current_lines += len(init_prompt.splitlines())

    # 2. خواندن فایل‌ها و ریختن در فایل‌های بخش‌بندی شده
    for file_path in all_target_files:
        rel_path = os.path.relpath(file_path, base_dir)

        # تعیین هدر متناسب با نوع فایل
        if file_path.endswith('.js'):
            header = f"\n\n{'/' * 50}\n// File: {rel_path}\n{'/' * 50}\n\n"
        elif file_path.endswith('.css'):
            header = f"\n\n{'/' * 50}\n/* File: {rel_path} */\n{'/' * 50}\n\n"
        else:
            header = f"\n\n# {'=' * 50}\n# File: {rel_path}\n# {'=' * 50}\n\n"

        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                content = f.read()
        except Exception as e:
            print(f"Error reading {file_path}: {e}")
            continue

        # ترکیب هدر و محتوای فایل
        combined_text = header + content
        lines_count = len(combined_text.splitlines())

        # بررسی اینکه آیا با اضافه کردن این فایل، تعداد خطوط از ماکزیمم می‌گذرد؟
        if current_lines + lines_count > max_lines and current_lines > 0:
            out_f.close()
            file_index += 1
            current_out_path = os.path.join(temp_dir, f'code_{mode}_{file_index}.txt')
            out_f = open(current_out_path, 'w', encoding='utf-8')
            current_lines = 0  # صفر کردن شمارنده خطوط برای فایل جدید

        # نوشتن محتوا در فایل فعلی
        out_f.write(combined_text)
        current_lines += lines_count

    # بستن آخرین فایل باز شده
    out_f.close()
    
    print(f"عملیات با موفقیت انجام شد. کدهای شما در {file_index} فایل متنی (txt) با الگوی نام گذاری code_{mode}_x.txt در پوشه {temp_dir} ذخیره شدند.")


if __name__ == "__main__":
    # تنظیم آرگومان‌های ورودی ترمینال
    parser = argparse.ArgumentParser(description="Collect Django/Svelte project files for LLM Prompts.")
    
    # آرگومان مد با پیش‌فرض 'all'
    parser.add_argument(
        'mode', 
        nargs='?', 
        default='all', 
        choices=['all', 'frn', 'bck'], 
        help="Choose extraction mode: 'all' (default), 'frn' (frontend + models), 'bck' (backend + models)"
    )
    
    args = parser.parse_args()
    
    # فراخوانی تابع با پارامتر انتخابی
    collect_django_files(args.mode)


# Run from Project Root:
# All Code:   py.exe .\admin_jobs\export_code_all.py
# Front Only: py.exe .\admin_jobs\export_code_all.py frn
# Back Only:  py.exe .\admin_jobs\export_code_all.py bck
