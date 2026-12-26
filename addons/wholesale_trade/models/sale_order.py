from collections import defaultdict
from contextlib import contextmanager

from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError

from .res_partner import PRICE_TIERS

# علامة لا يمكن إرسالها عبر الـ API (كائن Python وليس نصًا)، فلا يستطيع البائع استخدامها ليتخطى الفحص.
CHECKING_CHANGES = object()


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    # نحفظ النوع على الطلب نفسه: لو تغيّر نوع العميل لاحقًا لا تتغير أسعار الطلبات القديمة.
    price_tier = fields.Selection(
        PRICE_TIERS, 'نوع السعر',
        compute='_compute_price_tier', store=True, readonly=False, precompute=True,
    )

    @api.depends('partner_id')
    def _compute_price_tier(self):
        for order in self:
            order.price_tier = order.partner_id.commercial_partner_id.price_tier or 'retail'

    def write(self, vals):
        if not vals.get('locked', True) and any(self.mapped('locked')) and not self.env.su \
                and not self.env.user.has_group('sales_team.group_sale_manager'):
            # أودو يخفي الزر عن البائع، ولا يمنعه على السيرفر.
            raise UserError('فتح قفل الطلب المؤكد لمدير المبيعات فقط.')
        if vals.get('state') == 'sale':
            # زر التأكيد يمر من هنا، ومن يكتب الحالة مباشرة عبر الـ API أيضًا.
            self.filtered(lambda order: order.state != 'sale')._check_wholesale_rules()
        # ما يغيّر سعر السطور أو صاحب الدين. قائمة الأسعار يقفلها أودو بنفسه بعد التأكيد.
        if not {'order_line', 'partner_id', 'partner_invoice_id', 'price_tier', 'document_tax_mode'} & set(vals):
            return super().write(vals)
        with self._check_changes() as context:
            return super(SaleOrder, self.with_context(**context)).write(vals)

    def _skip_wholesale_rules(self):
        """للكاشير: بيعة دُفعت لا تُرفض."""
        return False

    def _check_wholesale_rules(self):
        """فحص التأكيد: لا خسارة، ولا دين فوق حد الائتمان."""
        if self._skip_wholesale_rules():
            return
        for order, problems in self._get_confirm_problems().items():
            order._refuse_or_log('تأكيد', problems)

    def _get_confirm_problems(self):
        """{الطلب: نصوص مشاكله}. موديول الفروع يضيف إليها ما لا يوجد في مخازن الفرع."""
        problems = {}
        # عند تأكيد عدة طلبات معًا لنفس العميل نجمعها، حتى لا يمر كل طلب وحده تحت الحد.
        already_checked = defaultdict(float)
        for order in self:
            customer = order.partner_invoice_id.commercial_partner_id
            problems[order] = [
                *order._get_loss_problems(), order._get_credit_limit_problem(already_checked[customer])]
            already_checked[customer] += order._get_total_in_company_currency()
        return problems

    @contextmanager
    def _check_changes(self):
        """فحص التعديل: يقارن كل طلب مؤكد قبل الحفظ وبعده، ويمنع ما زاد من خسارة أو دين.
        ما وافق عليه المدير من قبل يبقى كما هو، وإلا تعطّل أي تعديل بسيط في الطلب.
        حفظ الطلب يحفظ سطوره معه، فيعيد context يجعل الفحص مرة واحدة في النهاية.
        """
        if self.env.su or self._skip_wholesale_rules() \
                or self.env.context.get('wholesale_checking') is CHECKING_CHANGES:
            yield {}
            return
        # sudo: الدين يشمل ما لا يراه كل من يعدّل، مثل فواتير الطلب، والنتيجة رسالة فقط. env.user يبقى كما هو.
        orders = self.sudo()
        before = {
            order: (order._get_losses(), order._get_open_debt(), order.partner_invoice_id.commercial_partner_id)
            for order in orders if order.state == 'sale'}
        yield {'wholesale_checking': CHECKING_CHANGES}
        for order in orders.filtered(lambda order: order.state == 'sale'):
            # طلب لم يكن مؤكدًا قبل الحفظ: كل خسارته ودينه جديد.
            losses, debt, customer = before.get(order, ({}, 0.0, None))
            problems = order._get_loss_problems(losses)
            if customer != order.partner_invoice_id.commercial_partner_id \
                    or order.currency_id.compare_amounts(order._get_open_debt(), debt) > 0:
                problems.append(order._get_open_debt_problem())
            order._refuse_or_log('تعديل', problems)

    def _refuse_or_log(self, action, problems):
        """يمنع البائع، ويسمح للمدير مع تسجيل ملاحظة في سجل الطلب. action: تأكيد أو تعديل."""
        self.ensure_one()
        problems = [problem for problem in problems if problem]
        if not problems:
            return
        if self.env.user.has_group('sales_team.group_sale_manager'):
            # _message_log: ملاحظة داخلية فقط، بلا رسائل للمتابعين.
            self._message_log(
                body=Markup('<br/>').join(['تم ال%s بصلاحية المدير رغم التالي:' % action, *problems]))
        elif self.env.user._is_internal():
            raise UserError('\n'.join([
                'لا يمكن %s الطلب %s:' % (action, self.name), *problems, 'اطلب من مدير المبيعات %sه.' % action]))
        else:
            # العميل نفسه يؤكد من البوابة: لا نكشف له التكلفة أو تفاصيل الائتمان.
            raise UserError('لا يمكن تأكيد الطلب الآن. برجاء التواصل مع مندوب المبيعات.')

    def action_close_invoicing(self):
        """زر جديد في أودو 20 يُسقط ما لم يُفوتر من دين العميل، فنجعله للمدير فقط مثل زر إلغائه."""
        if not self.env.user.has_group('sales_team.group_sale_manager'):
            raise UserError('إغلاق الفواتير يُسقط باقي الطلب من دين العميل، فهو لمدير المبيعات فقط.')
        return super().action_close_invoicing()

    def _get_loss_problems(self, approved=None):
        """نصوص مشاكل الأسعار. approved: خسائر الطلب قبل التعديل، فنذكر ما زاد عنها فقط."""
        approved = approved or {}
        return self.env['sale.order.line']._describe_losses(
            line._get_loss_label() for line, loss in self._get_losses().items()
            if self.currency_id.compare_amounts(loss, approved.get(line, 0.0)) > 0)

    def _get_losses(self):
        """{السطر: كم يخسر المحل فيه}، بعد توزيع خصم الطلب على الأصناف. الكومبو كله في سطره الرئيسي."""
        self.ensure_one()
        share = self._get_discount_share()
        losses = {
            line: lines._get_loss(share) if len(lines) == 1 else lines._get_combo_loss(share)
            for line, lines in self._get_goods_lines()._group_by_combo().items()}
        if not self._get_goods_total():
            # خصم بلا بضاعة تتحمله، فالخصم نفسه هو الخسارة.
            losses.update({line: -line.price_subtotal for line in self._get_order_discount_lines()})
        return losses

    def _get_goods_lines(self):
        return self.order_line.filtered(
            lambda line: not line.display_type and not line.is_downpayment and not line._is_order_discount())

    def _get_goods_total(self):
        # round: لو خرجت الكمية ورجعت نفسها فالناتج صفر، وليس كسرًا صغيرًا من جمع الأرقام العشرية.
        return self.currency_id.round(sum(self._get_goods_lines().mapped('price_subtotal')))

    def _get_order_discount_lines(self):
        return self.order_line.filtered(lambda line: line._is_order_discount())

    def _get_discount_share(self):
        """ما يبقى من السعر بعد الخصم على الطلب كله. مثال: خصم 2% = 0.98.
        أودو يكتب هذا الخصم في سطر مستقل بالسالب، فنوزعه على الأصناف قبل المقارنة بالتكلفة.
        """
        goods_total = self._get_goods_total()
        discount = sum(self._get_order_discount_lines().mapped('price_subtotal'))
        return 1 + discount / goods_total if goods_total else 1

    def _get_credit_limit_problem(self, already_checked=0.0):
        self.ensure_one()
        return self.partner_invoice_id._get_credit_limit_problem(
            self.company_id, self._get_total_in_company_currency(), already_checked)

    def _get_open_debt(self):
        """ما على العميل من هذا الطلب ولم يصل للحسابات بعد."""
        self.ensure_one()
        return max(sum(line._get_open_amount() for line in self.order_line), 0.0)

    def _get_open_debt_problem(self):
        """حد الائتمان بعد تعديل طلب مؤكد. رصيد العميل يشمل الطلب نفسه، فنطرحه منه قبل أن نضيفه."""
        self.ensure_one()
        company = self.company_id
        debt = self.currency_id._convert(
            self._get_open_debt(), company.currency_id, company, fields.Date.context_today(self))
        return self.partner_invoice_id._get_credit_limit_problem(company, debt, already_checked=-debt)

    def _get_total_in_company_currency(self):
        self.ensure_one()
        return self.currency_id._convert(
            self.amount_total, self.company_id.currency_id, self.company_id,
            self.date_order or fields.Date.context_today(self))
