p = 'webui/app.py'
with open(p, 'r', encoding='utf-8') as f:
    text = f.read()

import re
# Replace emoji chars with safe text
text = re.sub(r'[\U00010000-\U0010FFFF]', '?', text)

with open(p, 'w', encoding='utf-8') as f:
    f.write(text)

print('All non-BMP chars replaced')
