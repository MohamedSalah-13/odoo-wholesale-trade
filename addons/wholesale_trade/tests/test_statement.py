from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from .common import WholesaleCommon


@tagged('post_install', '-at_install')
class TestStatement(WholesaleCommon):

    def _statement(self, user=None, **vals):
        return self.env['wholesale.customer.statement'].with_user(user or self.manager).create({
            'partner_id': self.wholesale.id, **vals})

    def _confirmed_invoice(self, qty):
        order = self._order(self.wholesale, qty=qty)
        order.action_confirm()
        return self._invoice(order)

    def test_invoice_payment_and_refund(self):
        invoice = self._confirmed_invoice(10)             # 800
        self._pay(invoice, 300)
        refund = invoice._reverse_moves([{'invoice_date': invoice.invoice_date}])
        refund.invoice_line_ids.quantity = 1              # مرتجع بقيمة 80
        refund.action_post()
        statement = self._statement()._get_statement()
        self.assertEqual(statement['opening'], 0)
        self.assertEqual({row['label'] for row in statement['rows']},
                         {'فاتورة مبيعات', 'سداد من العميل', 'مرتجع مبيعات'})
        self.assertEqual((statement['debit'], statement['credit']), (800, 380))
        self.assertEqual(statement['closing'], 420)
        self.assertEqual(statement['rows'][-1]['balance'], 420)
        # الرقم نفسه الذي يحسبه أودو كرصيد للعميل.
        self.assertEqual(self.wholesale.credit, 420)

    def test_opening_balance(self):
        self._confirmed_invoice(10)
        tomorrow = fields.Date.today() + timedelta(days=1)
        statement = self._statement(date_from=tomorrow, date_to=tomorrow)._get_statement()
        self.assertEqual((statement['opening'], statement['rows'], statement['closing']), (800, [], 800))

    def test_draft_invoice_not_included(self):
        order = self._order(self.wholesale, qty=10)
        order.action_confirm()
        order.sudo()._create_invoices()
        self.assertFalse(self._statement()._get_statement()['rows'])

    def test_report_renders(self):
        invoice = self._confirmed_invoice(10)
        html = self.env['ir.actions.report'].with_user(self.manager)._render_qweb_html(
            'wholesale_trade.report_customer_statement', self._statement().ids)[0].decode()
        self.assertIn(invoice.name, html)
        self.assertIn('المستحق على العميل', html)

    def test_salesman_cannot_open_statement(self):
        with self.assertRaises(AccessError):
            self._statement(user=self.salesman)

    def test_wrong_dates(self):
        with self.assertRaises(ValidationError):
            self._statement(date_from='2026-02-01', date_to='2026-01-01')
