from collections import defaultdict

from odoo import api, fields, models
from odoo.exceptions import AccessError
from odoo.fields import Domain

from .sale_order import IgnoredPosOrder


class ResPartner(models.Model):
    _inherit = 'res.partner'

    @api.model
    def _load_pos_data_fields(self, config):
        return super()._load_pos_data_fields(config) + ['price_tier']

    @api.depends_context('wholesale_ignored_pos_order')
    def _compute_credit_to_invoice(self):
        """البيع الآجل من الكاشير لا يصل للحسابات إلا عند إغلاق الوردية.
        نضيفه هنا فورًا، حتى لا يشتري العميل بالآجل طوال اليوم دون أن يظهر عليه شيء.
        """
        super()._compute_credit_to_invoice()
        company = self.env.company
        customers = self.commercial_partner_id & self
        if not customers or not company.account_use_credit_limit:
            return
        # sudo: بائع المبيعات والمحاسب قد لا يملكان صلاحية قراءة طلبات الكاشير.
        payments = self.env['pos.payment'].sudo().search([
            ('payment_method_id.type', '=', 'pay_later'),  # طريقة الدفع "حساب العميل"
            ('pos_order_id', 'not in', IgnoredPosOrder.ids_from_context(self.env)),
            ('pos_order_id.company_id', '=', company.id),
            ('pos_order_id.partner_id.commercial_partner_id', 'in', customers.ids),
            ('pos_order_id.state', '=', 'paid'),           # تصبح done عند إغلاق الوردية
            ('pos_order_id.account_move', '=', False),     # ما صدرت له فاتورة محسوب بالفعل
        ])
        on_account = defaultdict(float)
        for payment in payments:
            customer = payment.pos_order_id.partner_id.commercial_partner_id
            on_account[customer.id] += payment.currency_id._convert(
                payment.amount, company.currency_id, company, fields.Date.context_today(self))
        for customer in customers:
            customer.credit_to_invoice += on_account[customer.id]

    def get_pos_credit_problem(self, on_account, config_id, settled=(), order_uuid=False):
        """تستدعيها شاشة الكاشير قبل الدفع. تعيد نص المشكلة أو False.

        on_account: المدفوع على حساب العميل.
        settled: سطور أوامر البيع التي يحصّلها الكاشير، كل سطر:
            (رقم الأمر، رقم سطره أو False للعربون، الكمية، القيمة بالضريبة).
        order_uuid: طلب الكاشير نفسه، فقد يكون محفوظًا ويعدّل الكاشير طريقة دفعه.
        """
        if not self.env.user.has_group('point_of_sale.group_pos_user'):
            raise AccessError('هذه الخاصية للكاشير فقط.')
        self.check_access('read')
        return self.with_context(**self.env['pos.order']._get_ignore_context(order_uuid))._get_pos_credit_problem(
            on_account, config_id, settled)

    def _get_pos_credit_problem(self, on_account, config_id, settled=()):
        config = self.env['pos.config'].browse(config_id)
        company, today = config.company_id, fields.Date.context_today(self)
        pos_lines = defaultdict(list)
        for order_id, *values in settled:
            pos_lines[order_id].append(values)

        # كل عميل يُفحص بدينه: عرض السعر يصبح دينًا على صاحب فاتورته، ولو اختار الكاشير عميلًا آخر.
        new_debt = defaultdict(float)
        on_account = config.currency_id._convert(on_account, company.currency_id, company, today)
        new_debt[self.commercial_partner_id] = on_account
        # sudo: الكاشير لا يرى أوامر بيع زملائه، والنتيجة رسالة فقط.
        for order in self.env['sale.order'].sudo().browse(pos_lines).exists().filtered(
                lambda order: order.company_id == company):
            customer = order.partner_invoice_id.commercial_partner_id.with_env(self.env)
            cleared = order._get_debt_cleared_in_pos(pos_lines[order.id])
            if order.state in ('draft', 'sent'):
                debt = order._get_open_debt() - cleared       # سيتأكد كله بعد الدفع
            elif order.state == 'sale':
                debt = -cleared                               # محسوب عليه بالفعل، فلا نحسبه مرتين
            else:
                continue
            new_debt[customer] += order.currency_id._convert(debt, company.currency_id, company, today)
        is_edited = self.env.context.get('wholesale_payments_edited')
        problems = []
        for customer, amount in new_debt.items():
            if customer and company.currency_id.compare_amounts(amount, 0) > 0:
                problems.append(customer._get_credit_limit_problem(company, amount))
            elif customer and customer == self.commercial_partner_id and is_edited and on_account > 0:
                # الدفع القديم سدّد أمر البيع، والدفع الجديد يعيده دينًا. فالدين يزيد وإن لم تزد البضاعة.
                problems.append(customer._get_credit_limit_problem(
                    company, on_account, already_checked=amount - on_account))
        return '\n'.join(filter(None, problems)) or False

    @api.model
    def _get_open_orders_domain(self):
        return Domain.OR([
            super()._get_open_orders_domain(),
            # عربون خُصم من الحساب ثم رُدّ للعميل في الكاشير: عليه من جديد، مع أن أودو يعتبر الأمر منتهيًا.
            [('order_line', 'any', [
                ('is_downpayment', '=', True), ('pos_order_line_ids.refund_orderline_ids', '!=', False)])],
            # أمر سدّده الطلب المستبعد: منتهٍ عند أودو، ودينه مفتوح في هذا الحساب.
            [('order_line.pos_order_line_ids.order_id', 'in', IgnoredPosOrder.ids_from_context(self.env))]])
