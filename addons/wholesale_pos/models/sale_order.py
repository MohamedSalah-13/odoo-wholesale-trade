from odoo import models

# علامة لا يمكن إرسالها عبر الـ API (كائن Python وليس نصًا أو رقمًا)،
# فلا يستطيع البائع استخدامها ليتخطى القواعد.
PAID_IN_POS = object()


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def _check_wholesale_rules(self):
        """عرض السعر المدفوع من الكاشير يؤكده أودو بعد الدفع. القواعد طُبقت في شاشة الكاشير
        قبل الدفع، ورفض التأكيد الآن يعني فلوسًا في الدرج بلا طلب محفوظ.
        """
        if self.env.context.get('wholesale_paid_in_pos') is PAID_IN_POS:
            return
        super()._check_wholesale_rules()
