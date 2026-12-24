# أودو ومعه Chrome، لأن اختبار شاشة الكاشير يفتح متصفحًا حقيقيًا. للاختبارات فقط، ولا يصل للعميل.
ARG ODOO_IMAGE
FROM $ODOO_IMAGE

# الإصدار الذي يختبر به فريق أودو نفسه: github.com/odoo/runbot، ملف runbot/data/dockerfile_data.xml
ARG CHROME=155.0.8059.84-1

USER root
RUN curl -fsSLo /tmp/chrome.deb \
        "https://dl.google.com/linux/chrome/deb/pool/main/g/google-chrome-stable/google-chrome-stable_${CHROME}_amd64.deb" \
    && apt-get update \
    && apt-get install -y --no-install-recommends /tmp/chrome.deb python3-websocket \
    && rm -rf /tmp/chrome.deb /var/lib/apt/lists/*
USER odoo
