from lxml import etree

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Command
from odoo.tests import Form, new_test_user, tagged
from odoo.tools.safe_eval import safe_eval

from .common import BranchCommon


@tagged('post_install', '-at_install')
class TestBranchTransfer(BranchCommon):
    """المنصورة تطلب بضاعة من القاهرة. في القاهرة 10 قطع."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cairo_keeper, cls.mansoura_keeper, cls.giza_keeper = [
            new_test_user(cls.env, login=login, groups='stock.group_stock_user')
            for login in ('cairo_keeper', 'mansoura_keeper', 'giza_keeper')]
        cls.cairo_seller, cls.mansoura_seller = [
            new_test_user(cls.env, login=login, groups='sales_team.group_sale_salesman_all_leads')
            for login in ('cairo_seller', 'mansoura_seller')]
        # أودو لا يرسل رسالة من مستخدم بلا بريد إلى من له بريد، ولا يجب أن يوقف ذلك البضاعة.
        (cls.mansoura_keeper | cls.cairo_seller).email = False
        cls.cairo.user_ids = [Command.link(cls.cairo_keeper.id), Command.link(cls.cairo_seller.id)]
        cls.mansoura.user_ids = [Command.link(cls.mansoura_keeper.id), Command.link(cls.mansoura_seller.id)]
        cls.giza_store = cls.env['stock.warehouse'].create({'name': 'مخزن الجيزة', 'code': 'GIZA'})
        cls.giza = cls.env['wholesale.branch'].create({
            'name': 'الجيزة', 'warehouse_ids': [Command.link(cls.giza_store.id)],
            'user_ids': [Command.link(cls.giza_keeper.id)]})
        cls.transit = cls.env.company.internal_transit_location_id
        cls.lost = cls.product.property_stock_inventory
        cls.env['stock.quant']._update_available_quantity(cls.product, cls.cairo_store.lot_stock_id, 10)

    # خطوات التحويل، كل منها بمستخدمها

    def _draft(self, *qtys, user=None, **vals):
        """qtys: كمية الزيت، أو أزواج (صنف، كمية)."""
        lines = [qty if isinstance(qty, tuple) else (self.product, qty) for qty in qtys]
        return self.env['wholesale.branch.transfer'].with_user(user or self.mansoura_seller).create({
            'warehouse_id': self.cairo_store.id, 'dest_warehouse_id': self.mansoura_shop.id,
            'line_ids': [Command.create({'product_id': product.id, 'qty': qty}) for product, qty in lines], **vals})

    def _requested(self, *qtys):
        transfer = self._draft(*qtys)
        transfer.action_request()
        return transfer

    def _approved(self, *qtys):
        transfer = self._requested(*qtys)
        transfer.with_user(self.cairo_keeper).action_approve()
        return transfer

    def _sent(self, *qtys):
        transfer = self._approved(*qtys)
        transfer.with_user(self.cairo_keeper).action_send()
        return transfer

    def _receive(self, transfer, qty, reason='مكسورة'):
        transfer = transfer.with_user(self.mansoura_keeper)
        transfer.line_ids.write({'received_qty': qty, 'reason': reason})
        transfer.action_receive()

    def _short(self, received=8):
        """خرج 10 ووصل أقل."""
        transfer = self._sent(10)
        self._receive(transfer, received)
        self.assertEqual(transfer.state, 'difference')
        return transfer

    # الموجود بعد كل خطوة

    def _on_hand(self, location, product=None):
        return sum(self.env['stock.quant'].search([
            ('product_id', '=', (product or self.product).id), ('location_id', '=', location.id)]).mapped('quantity'))

    def _assert_goods(self, cairo, on_the_way, mansoura):
        self.assertEqual(
            [self._on_hand(place) for place in (
                self.cairo_store.lot_stock_id, self.transit, self.mansoura_shop.lot_stock_id)],
            [cairo, on_the_way, mansoura])

    def _picking(self, transfer, warehouse):
        return transfer.sudo().picking_ids.filtered(
            lambda picking: picking.picking_type_id.warehouse_id == warehouse and picking.state != 'cancel')

    # الطريق كله

    def test_goods_go_from_branch_to_branch(self):
        """البضاعة تخرج من القاهرة، ثم تدخل المنصورة عند استلامها، ولا تتغير تكلفتها."""
        cost, value = self.product.standard_price, self.product.total_value
        transfer = self._draft(6)
        self.assertRegex(transfer.name, r'^BT\d{5}$')
        self.assertEqual((transfer.branch_id, transfer.dest_branch_id), (self.cairo, self.mansoura))
        self.assertEqual(transfer.line_ids.available_qty, 10)
        transfer.action_request()
        self.assertEqual((transfer.state, transfer.line_ids.approved_qty), ('requested', 6))
        self._assert_goods(10, 0, 0)

        transfer.with_user(self.cairo_keeper).action_approve()
        self.assertEqual((transfer.state, transfer.line_ids.sent_qty), ('approved', 6))
        self._assert_goods(10, 0, 0)
        self.assertEqual(self.cairo._get_free_qty(self.product), 4, 'ما وُعدت به المنصورة لا تبيعه القاهرة')

        transfer.with_user(self.cairo_keeper).action_send()
        self.assertEqual((transfer.state, transfer.line_ids.received_qty), ('sent', 6))
        self._assert_goods(4, 6, 0)
        self.assertTrue(self.transit.active, 'أودو يخفي الموقع المؤرشف من تقرير المخزون')
        self.assertEqual(self.mansoura._get_free_qty(self.product), 0, 'لا تُباع قبل أن تصل')

        transfer.with_user(self.mansoura_keeper).action_receive()
        self.assertEqual((transfer.state, transfer.has_difference), ('done', False))
        self._assert_goods(4, 0, 6)
        self.assertEqual(self.mansoura._get_free_qty(self.product), 6)
        self.product.invalidate_recordset()
        self.assertEqual((self.product.standard_price, self.product.total_value), (cost, value))

    def test_approve_and_send_less(self):
        """طلبت 9، ووافقت القاهرة على 7، وخرج 5. لا يبقى إذن بالباقي، ولا يُحسب فرقًا."""
        transfer = self._requested(9)
        cairo = transfer.with_user(self.cairo_keeper)
        cairo.line_ids.approved_qty = 7
        cairo.action_approve()
        cairo.line_ids.sent_qty = 5
        cairo.action_send()
        self._assert_goods(5, 5, 0)
        self.assertEqual(self.cairo._get_free_qty(self.product), 5, 'ما لم يخرج عاد متاحًا للبيع')
        transfer.with_user(self.mansoura_keeper).action_receive()
        self.assertEqual((transfer.state, transfer.line_ids.difference_qty), ('done', 0))
        self.assertEqual(sorted(transfer.sudo().picking_ids.mapped('state')), ['done', 'done'])
        self._assert_goods(5, 0, 5)

    def test_one_of_two_products(self):
        """صنفان: الأول رُفض، والثاني وصل."""
        sugar = self._product('سكر 1 كيلو')
        self._stock(self.cairo_store, 20, sugar)
        transfer = self._requested(3, (sugar, 20))
        cairo = transfer.with_user(self.cairo_keeper)
        cairo.line_ids[0].approved_qty = 0
        cairo.action_approve()
        self.assertEqual(self._picking(transfer, self.cairo_store).move_ids.product_id, sugar)
        cairo.action_send()
        transfer.with_user(self.mansoura_keeper).action_receive()
        self.assertEqual(transfer.state, 'done')
        self._assert_goods(10, 0, 0)
        self.assertEqual(self._on_hand(self.mansoura_shop.lot_stock_id, sugar), 20)

    def test_carton(self):
        """طلب دستة وفي القاهرة 10 قطع: لا تكفي. وبعد وصول المزيد تصل 12 قطعة."""
        self.env.user.group_ids += self.env.ref('uom.group_uom')
        self.product.uom_ids = self.dozen
        transfer = self._draft(1)
        transfer.line_ids.uom_id = self.dozen
        self.assertEqual(transfer.line_ids.available_qty, 0.83)
        transfer.action_request()
        with self.assertRaisesRegex(UserError, 'المطلوب 12 .*والمتاح 10'):
            transfer.with_user(self.cairo_keeper).action_approve()
        self._stock(self.cairo_store, 5)
        transfer.with_user(self.cairo_keeper).action_approve()
        transfer.with_user(self.cairo_keeper).action_send()
        transfer.with_user(self.mansoura_keeper).action_receive()
        self._assert_goods(3, 0, 12)

    def test_lots_arrive_as_sent(self):
        """في الطريق بضاعة أقدم ليست من التحويل. ما يُستلم وما يضيع هو رقم التشغيل الذي خرج فيه."""
        milk = self._product('لبن', tracking='lot')
        older, sent = self.env['stock.lot'].create([
            {'name': name, 'product_id': milk.id} for name in ('OLDER', 'SENT')])
        for place, lot in ((self.transit, older), (self.cairo_store.lot_stock_id, sent)):
            self.env['stock.quant']._update_available_quantity(milk, place, 5, lot_id=lot)
        transfer = self._sent((milk, 5))
        self._receive(transfer, 4)
        transfer.with_user(self.manager).action_settle()
        quants = self.env['stock.quant'].search([('product_id', '=', milk.id), ('quantity', '!=', 0)])
        self.assertEqual({(quant.location_id, quant.lot_id): quant.quantity for quant in quants}, {
            (self.transit, older): 5, (self.mansoura_shop.lot_stock_id, sent): 4, (self.lost, sent): 1})

    # الفرق

    def test_receive_less_needs_a_reason(self):
        transfer = self._sent(10).with_user(self.mansoura_keeper)
        transfer.line_ids.received_qty = 8
        self.assertEqual((transfer.line_ids.difference_qty, transfer.has_difference), (2, True))
        with self.assertRaisesRegex(UserError, r'سبب الفرق: زيت 1 لتر \(2 '):
            transfer.action_receive()
        transfer.line_ids.reason = 'كرتونة مكسورة'
        transfer.action_receive()
        self.assertEqual(transfer.state, 'difference')
        self._assert_goods(0, 2, 8)

    def test_loss_is_for_the_manager(self):
        """من 2 لم تصلا: وجدت القاهرة واحدة، والأخرى خسارة يسجلها المدير فقط."""
        value = self.product.total_value
        transfer = self._short()
        cairo = transfer.with_user(self.cairo_keeper)
        cairo.line_ids.returned_qty = 1
        self.assertEqual(transfer.line_ids.lost_qty, 1)
        with self.assertRaisesRegex(UserError, r'الخسارة لمدير المبيعات:\nزيت 1 لتر \(1 '):
            cairo.action_settle()
        transfer.with_user(self.manager).action_settle()
        self.assertEqual(transfer.state, 'done')
        self._assert_goods(1, 0, 8)
        self.assertEqual(self._on_hand(self.lost), 1)
        self.product.invalidate_recordset()
        self.assertEqual(self.product.standard_price, 70)
        self.assertEqual(value - self.product.total_value, 70, 'القطعة الضائعة تخرج من قيمة المخزون')

    def test_keeper_finds_all_of_it(self):
        """وُجد كله في القاهرة، فلا خسارة ولا حاجة إلى المدير."""
        transfer = self._short()
        cairo = transfer.with_user(self.cairo_keeper)
        cairo.line_ids.returned_qty = 2
        cairo.action_settle()
        self.assertEqual((transfer.state, transfer.line_ids.lost_qty), ('done', 0))
        self._assert_goods(2, 0, 8)
        moves = self.env['stock.move'].search([('branch_transfer_line_id', '=', transfer.line_ids.id)])
        self.assertIn(transfer.name, moves.filtered(lambda move: not move.picking_id).mapped('reference'))

    def test_rest_arrives_later(self):
        """وصل 8، ثم وصلت واحدة بعد يوم. تبقى واحدة فرقًا."""
        transfer = self._short()
        with self.assertRaisesRegex(UserError, 'لفرع المنصورة'):
            transfer.with_user(self.cairo_keeper).action_receive_rest()
        transfer.with_user(self.cairo_keeper).line_ids.returned_qty = 1   # ظنّ أنها عنده
        keeper = transfer.with_user(self.mansoura_keeper)
        keeper.action_receive_rest()
        self.assertEqual((transfer.state, transfer.line_ids.received_qty), ('sent', 10))
        self.assertEqual(transfer.sudo()._get_open_picking().move_ids.product_uom_qty, 2)
        with self.assertRaisesRegex(UserError, 'استلمت من قبل 8'):
            self._receive(transfer, 7)
        self._receive(transfer, 9)
        self.assertEqual((transfer.state, transfer.line_ids.difference_qty), ('difference', 1))
        self._assert_goods(0, 1, 9)
        keeper.action_receive_rest()
        keeper.action_receive()
        self.assertEqual((transfer.state, transfer.line_ids.difference_qty), ('done', 0))
        self._assert_goods(0, 0, 10)

    def test_nothing_arrived(self):
        """رجعت السيارة كما هي: المنصورة تستلم صفرًا، والقاهرة ترجع بضاعتها."""
        transfer = self._sent(10)
        with self.assertRaisesRegex(UserError, 'خرجت بضاعة'):
            transfer.with_user(self.mansoura_keeper).action_cancel()
        self._receive(transfer, 0, 'رجعت السيارة')
        self.assertEqual(transfer.state, 'difference')
        self.assertFalse(transfer.sudo()._get_open_picking(), 'لا يبقى إذن استلام مفتوحًا')
        self._assert_goods(0, 10, 0)
        cairo = transfer.with_user(self.cairo_keeper)
        cairo.line_ids.returned_qty = 10
        cairo.action_settle()
        self.assertEqual(transfer.state, 'done')
        self._assert_goods(10, 0, 0)

    # الكمية لا تكفي

    def test_approve_more_than_available(self):
        """من 10 في القاهرة وُعد عميل بـ 4، فالمتاح 6. المدير يوافق، ويُسجَّل ذلك."""
        order = self._order(self.wholesale, qty=4, user=self.manager)
        order.warehouse_id = self.cairo_store
        order.action_confirm()
        transfer = self._requested(7)
        with self.assertRaisesRegex(UserError, r'المتاح في فرع القاهرة: زيت 1 لتر \(المطلوب 7 .*والمتاح 6'):
            transfer.with_user(self.cairo_keeper).action_approve()
        self.assertEqual(transfer.state, 'requested')
        transfer.with_user(self.manager).action_approve()
        self.assertEqual(transfer.state, 'approved')
        self.assertIn('بصلاحية المدير', transfer.message_ids[0].body + transfer.message_ids[1].body)

    def test_goods_must_be_in_the_warehouse(self):
        """بضاعة المنصورة في المخزن الخلفي، والتحويل من المحل. لا تخرج قبل نقلها إليه."""
        self._stock(self.mansoura_store, 5)
        transfer = self._draft(
            5, user=self.mansoura_keeper, warehouse_id=self.mansoura_shop.id, dest_warehouse_id=self.cairo_store.id)
        transfer.action_request()
        transfer.action_approve()
        with self.assertRaisesRegex(UserError, r'الموجود في محل المنصورة: زيت 1 لتر \(المطلوب 5 .*والمتاح 0'):
            transfer.action_send()
        self.assertEqual(transfer.state, 'approved')
        self._stock(self.mansoura_shop, 5)
        transfer.action_send()
        self.assertEqual(transfer.state, 'sent')

    def test_choose_another_warehouse_of_the_branch(self):
        """القاهرة تطلب من محل المنصورة، والمنصورة ترسل من مخزنها الخلفي."""
        self._stock(self.mansoura_store, 5)
        transfer = self._draft(
            5, user=self.cairo_seller, warehouse_id=self.mansoura_shop.id, dest_warehouse_id=self.cairo_store.id)
        transfer.action_request()
        transfer = transfer.with_user(self.mansoura_keeper)
        with self.assertRaisesRegex(UserError, 'من فرع المنصورة'):
            transfer.warehouse_id = self.giza_store
        transfer.warehouse_id = self.mansoura_store
        transfer.action_approve()
        transfer.action_send()
        self.assertEqual(self._on_hand(self.mansoura_store.lot_stock_id), 0)

    # الرفض والإلغاء والتعديل

    def test_refuse(self):
        transfer = self._requested(5)
        cairo = transfer.with_user(self.cairo_keeper)
        with self.assertRaisesRegex(UserError, 'سبب الرفض'):
            cairo.action_refuse()
        cairo.refuse_reason = 'البضاعة محجوزة لعميل'
        cairo.action_refuse()
        self.assertEqual(transfer.state, 'cancel')
        self.assertFalse(transfer.sudo().picking_ids)
        copy = transfer.copy()
        self.assertEqual((copy.state, copy.line_ids.qty, copy.line_ids.approved_qty), ('draft', 5, 0))
        self.assertFalse(copy.refuse_reason)

    def test_approve_nothing(self):
        transfer = self._requested(5).with_user(self.cairo_keeper)
        transfer.line_ids.approved_qty = 0
        with self.assertRaisesRegex(UserError, 'ارفض الطلب'):
            transfer.action_approve()
        transfer.line_ids.approved_qty = 5
        transfer.action_approve()
        transfer.line_ids.sent_qty = 0
        with self.assertRaisesRegex(UserError, 'ألغِ التحويل'):
            transfer.action_send()

    def test_cancel_before_sending(self):
        """البائع الذي طلب يلغي طلبه، فتعود البضاعة متاحة في القاهرة."""
        transfer = self._approved(6)
        self.assertEqual(self.cairo._get_free_qty(self.product), 4)
        with self.assertRaisesRegex(UserError, 'لأمين مخزن فرع القاهرة'):
            transfer.with_user(self.cairo_seller).action_cancel()
        transfer.with_user(self.mansoura_seller).action_cancel()
        self.assertEqual((transfer.state, transfer.sudo().picking_ids.state), ('cancel', 'cancel'))
        self.assertEqual(self.cairo._get_free_qty(self.product), 10)

    def test_correct_the_request(self):
        transfer = self._requested(5)
        with self.assertRaisesRegex(UserError, 'لا تُكتب هذه الخانة .*: المطلوب'):
            transfer.line_ids.qty = 6
        transfer.action_draft()
        transfer.line_ids.qty = 6
        transfer.action_request()
        self.assertEqual(transfer.line_ids.approved_qty, 6)
        with self.assertRaisesRegex(UserError, 'لا يُحذف إلا التحويل المسودة'):
            transfer.unlink()
        with self.assertRaisesRegex(UserError, 'لا يُحذف صنف'):
            transfer.line_ids.unlink()
        transfer.action_draft()
        transfer.unlink()
        with self.assertRaisesRegex(UserError, 'حالته الآن: ينتظر الإرسال'):
            self._approved(5).action_draft()

    # من يفعل ماذا؟

    def test_each_step_belongs_to_a_branch(self):
        transfer = self._requested(5)
        steps = [
            ('action_approve', self.cairo_keeper, 'القاهرة'), ('action_send', self.cairo_keeper, 'القاهرة'),
            ('action_receive', self.mansoura_keeper, 'المنصورة')]
        for step, keeper, branch in steps:
            other = (self.cairo_keeper | self.mansoura_keeper) - keeper
            with self.subTest(step=step):
                with self.assertRaisesRegex(UserError, 'هذه الخطوة لفرع %s' % branch):
                    getattr(transfer.with_user(other), step)()
                seller = self.cairo_seller if keeper == self.cairo_keeper else self.mansoura_seller
                with self.assertRaisesRegex(UserError, 'لأمين مخزن فرع %s' % branch):
                    getattr(transfer.with_user(seller), step)()
                getattr(transfer.with_user(keeper), step)()
                with self.assertRaisesRegex(UserError, 'حالته الآن'):
                    getattr(transfer.with_user(keeper), step)()
        self.assertEqual(transfer.state, 'done')

    def test_others_only_read(self):
        """موظف آخر في الفرع، ككاشير أو محاسب: يرى التحويل، ولا يستطيع حتى الخطوات التي لا تحتاج أمين مخزن."""
        reader = new_test_user(self.env, login='mansoura_reader', groups='base.group_user')
        self.mansoura.user_ids = [Command.link(reader.id)]
        for transfer, steps in [
                (self._draft(5), ['action_request', 'action_cancel']),
                (self._requested(5), ['action_draft', 'action_cancel'])]:
            transfer = transfer.with_user(reader)
            self.env.invalidate_all()        # وإلا قرأ ما حسبه مستخدم آخر
            self.assertEqual((transfer.line_ids.qty, transfer.line_ids.available_qty), (5, 10))
            state = transfer.state
            for step in steps:
                with self.subTest(step=step), self.assertRaises(AccessError):
                    getattr(transfer, step)()
            self.assertEqual(transfer.state, state)

    def test_no_quantity_is_written_out_of_turn(self):
        """الأرقام تطابق البضاعة: لا يكتبها فرع آخر، ولا في غير وقتها، ولا الحالة نفسها."""
        transfer = self._requested(5)
        with self.assertRaisesRegex(UserError, 'هذه الخطوة لفرع القاهرة'):
            transfer.with_user(self.mansoura_keeper).line_ids.approved_qty = 1
        with self.assertRaisesRegex(UserError, 'لأمين مخزن فرع القاهرة'):
            transfer.with_user(self.cairo_seller).line_ids.approved_qty = 1
        with self.assertRaisesRegex(UserError, 'هذه الخطوة لفرع القاهرة'):
            transfer.with_user(self.mansoura_keeper).refuse_reason = 'لا نريدها'
        cairo = transfer.with_user(self.cairo_keeper)
        for name in ('sent_qty', 'received_qty', 'returned_qty'):
            with self.assertRaisesRegex(UserError, 'لا تُكتب هذه الخانة'):
                cairo.line_ids[name] = 1
        with self.assertRaisesRegex(UserError, 'لا تُكتب هذه الخانة .*: الحالة'):
            cairo.state = 'done'
        with self.assertRaisesRegex(UserError, 'لا تُكتب هذه الخانة .*: الحالة'):
            self._draft(1, state='sent')
        with self.assertRaisesRegex(UserError, 'لا تُكتب هذه الخانة'):
            transfer.line_ids = [Command.create({'product_id': self._product('سكر').id, 'qty': 1})]
        # الرسائل مسموحة في كل وقت.
        transfer.with_user(self.manager).message_post(body='متى تصل؟')
        transfer.with_user(self.manager).message_subscribe(self.manager.partner_id.ids)

    def test_quantities_never_grow(self):
        transfer = self._requested(5)
        cairo, keeper = transfer.with_user(self.cairo_keeper), transfer.with_user(self.mansoura_keeper)
        with self.assertRaisesRegex(ValidationError, 'الموافق عليه'):
            cairo.line_ids.approved_qty = 6
        with self.assertRaisesRegex(ValidationError, 'الموافق عليه'):
            cairo.line_ids.approved_qty = -1
        cairo.action_approve()
        with self.assertRaisesRegex(ValidationError, 'الخارج'):
            cairo.line_ids.sent_qty = 6
        cairo.action_send()
        with self.assertRaisesRegex(ValidationError, 'المستلم'):
            keeper.line_ids.received_qty = 6
        with self.assertRaisesRegex(ValidationError, 'المستلم'):
            keeper.line_ids.received_qty = -1
        self._receive(transfer, 3)
        with self.assertRaisesRegex(ValidationError, 'رجع إلى المرسل'):
            cairo.line_ids.returned_qty = 3
        with self.assertRaisesRegex(ValidationError, 'أكبر من صفر'):
            self._draft(0)

    def test_who_sees_the_transfer(self):
        """يراه الفرعان ومدير الشركة، ولا يراه فرع ثالث."""
        transfer = self._requested(5)
        everyone = self.cairo_seller | self.cairo_keeper | self.mansoura_keeper | self.giza_keeper | self.manager
        search = [('id', '=', transfer.id)]
        self.assertEqual(
            everyone.filtered(lambda user: transfer.with_user(user).search(search)), everyone - self.giza_keeper)
        self.assertEqual(
            everyone.filtered(lambda user: transfer.line_ids.with_user(user).search([('transfer_id', '=', transfer.id)])),
            everyone - self.giza_keeper)
        for records in (transfer, transfer.line_ids):
            with self.assertRaisesRegex(AccessError, 'يتبع فرع: القاهرة'):
                records.with_user(self.giza_keeper).check_access('read')
        with self.assertRaisesRegex(AccessError, 'يتبع فرع: القاهرة'):
            self._draft(1, user=self.giza_keeper)

    def test_companies_are_separate(self):
        """مدير بلا فرع يرى كل الفروع، لكن في شركته فقط. والأصناف مثل التحويل نفسه."""
        other = self.env['res.company'].create({'name': 'شركة أخرى'})
        stores = self.env['stock.warehouse'].create([
            {'name': name, 'code': name, 'company_id': other.id} for name in ('ALEX', 'TANTA')])
        for store in stores:
            self.env['wholesale.branch'].create(
                {'name': store.name, 'company_id': other.id, 'warehouse_ids': [Command.link(store.id)]})
        transfer = self.env['wholesale.branch.transfer'].sudo().with_company(other).create({
            'warehouse_id': stores[0].id, 'dest_warehouse_id': stores[1].id,
            'line_ids': [Command.create({'product_id': self.product.id, 'qty': 1})]})
        self.assertEqual(transfer.company_id, other)
        for records in (transfer, transfer.line_ids):
            records = self.env[records._name].with_user(self.manager).browse(records.ids)
            self.assertFalse(records.search([('id', 'in', records.ids)]))
            self.assertFalse(records.has_access('read'))

    def test_two_branches(self):
        for source, dest, message in [
                (self.mansoura_store, self.mansoura_shop, 'في فرع واحد'),
                (self.env['stock.warehouse'].create({'name': 'بلا فرع', 'code': 'NOBR'}), self.mansoura_shop, 'فرع')]:
            with self.assertRaisesRegex(ValidationError, message):
                self._draft(1, warehouse_id=source.id, dest_warehouse_id=dest.id)

    def test_waiting_for_my_branch(self):
        """التصفية "تنتظر فرعي" تعرض الخطوة عند الفرع الذي عليه، وتُضاف إلى "لم تنته" ولا تلغيها."""
        arch = etree.fromstring(self.env['wholesale.branch.transfer'].get_view(view_type='search')['arch'])
        my_turn = arch.find(".//filter[@name='my_turn']")
        # المتصفح يجمع بكلمة "أو" ما ليس بينه فاصل.
        self.assertEqual(my_turn.xpath('preceding-sibling::*[1]')[0].tag, 'separator')

        def waits_for(transfer):
            return [user for user in (self.cairo_keeper, self.mansoura_keeper, self.giza_keeper)
                    if transfer.with_user(user).search(
                        safe_eval(my_turn.get('domain'), {'uid': user.id}) + [('id', '=', transfer.id)])]

        transfer = self._draft(10)
        self.assertEqual(waits_for(transfer), [self.mansoura_keeper])
        transfer.action_request()
        self.assertEqual(waits_for(transfer), [self.cairo_keeper])
        transfer.with_user(self.cairo_keeper).action_approve()
        self.assertEqual(waits_for(transfer), [self.cairo_keeper])
        transfer.with_user(self.cairo_keeper).action_send()
        self.assertEqual(waits_for(transfer), [self.mansoura_keeper])
        self._receive(transfer, 8)
        self.assertEqual(waits_for(transfer), [self.cairo_keeper])
        cairo = transfer.with_user(self.cairo_keeper)
        cairo.line_ids.returned_qty = 2
        cairo.action_settle()
        self.assertEqual((transfer.state, waits_for(transfer)), ('done', []))

    def test_form(self):
        """المخزن المستلم يبدأ بمخزن المستخدم، والشاشة تفتح في كل مرحلة لكل فرع."""
        form = Form(self.env['wholesale.branch.transfer'].with_user(self.mansoura_keeper))
        self.assertIn(form.dest_warehouse_id, self.mansoura.warehouse_ids)
        form.warehouse_id = self.cairo_store
        with form.line_ids.new() as line:
            line.product_id = self.product
            line.qty = 4
            self.assertEqual(line.available_qty, 10)
        transfer = form.save()
        transfer.action_request()
        with Form(transfer.with_user(self.cairo_keeper)) as form, form.line_ids.edit(0) as line:
            line.approved_qty = 3
        transfer.with_user(self.cairo_keeper).action_approve()
        transfer.with_user(self.cairo_keeper).action_send()
        with Form(transfer) as form, form.line_ids.edit(0) as line:
            line.received_qty = 2
            self.assertEqual(line.difference_qty, 1)
            line.reason = 'ناقصة'
        transfer.action_receive()
        with Form(transfer.with_user(self.cairo_keeper)) as form, form.line_ids.edit(0) as line:
            line.returned_qty = 1
        transfer.with_user(self.cairo_keeper).action_settle()
        self.assertEqual(transfer.state, 'done')

    # من شاشة المخزن

    def test_validate_from_the_warehouse_screen(self):
        """من يصدّق إذن الخروج أو الاستلام من شاشة المخزن لا يترك التحويل خلفه."""
        transfer = self._approved(6)
        picking = self._picking(transfer, self.cairo_store).with_user(self.cairo_keeper)
        with self.assertRaises(AccessError):
            picking.with_user(self.mansoura_keeper).check_access('read')
        picking.move_ids.quantity = 5
        self.assertIs(picking.button_validate(), True, 'بلا سؤال عن الباقي')
        self.assertEqual((transfer.state, transfer.line_ids.sent_qty), ('sent', 5))
        self._assert_goods(5, 5, 0)
        receipt = self._picking(transfer, self.mansoura_shop).with_user(self.mansoura_keeper)
        self.assertEqual(receipt.state, 'assigned')
        receipt.move_ids.quantity = 4
        self.assertIs(receipt.button_validate(), True)
        self.assertEqual((transfer.state, transfer.line_ids.difference_qty), ('difference', 1))
        self._assert_goods(5, 1, 4)
        # من شاشة المخزن لا يُكتب السبب، فيُطلب عند التسوية.
        cairo = transfer.with_user(self.cairo_keeper)
        cairo.line_ids.returned_qty = 1
        with self.assertRaisesRegex(UserError, 'سبب الفرق'):
            cairo.action_settle()
        cairo.line_ids.reason = 'خطأ في العد'
        cairo.action_settle()
        self._assert_goods(6, 0, 4)

    def test_receive_on_a_shelf(self):
        """أمين المخزن يختار رفًا داخل مخزنه. البضاعة وصلت، فليست فرقًا ولا خسارة."""
        transfer = self._sent(6)
        shelf = self.env['stock.location'].create(
            {'name': 'رف 1', 'location_id': self.mansoura_shop.lot_stock_id.id})
        self._picking(transfer, self.mansoura_shop).with_user(self.mansoura_keeper).location_dest_id = shelf
        self._receive(transfer, 4)
        self.assertEqual((transfer.state, transfer.line_ids.difference_qty), ('difference', 2))
        transfer.with_user(self.mansoura_keeper).action_receive_rest()
        transfer.with_user(self.mansoura_keeper).action_receive()
        self.assertEqual((transfer.state, transfer.line_ids.received_qty), ('done', 6))
        self.assertEqual(self._on_hand(shelf), 4)
        self._assert_goods(4, 0, 2)

    def test_goods_stay_between_the_two_warehouses(self):
        """لو تغيّر المكان في الإذن أو في سطر منه، تصل البضاعة إلى مخزن لا يعرفه التحويل."""
        transfer = self._approved(6)
        elsewhere = self.giza_store.lot_stock_id
        picking = self._picking(transfer, self.cairo_store).with_user(self.cairo_keeper)
        for change in (picking, picking.move_line_ids):
            change.location_dest_id = elsewhere
            with self.assertRaisesRegex(UserError, 'داخل %s' % self.cairo_store.name):
                picking.button_validate()
            picking.location_dest_id = picking.move_line_ids.location_dest_id = self.transit
        picking.button_validate()
        receipt = self._picking(transfer, self.mansoura_shop).with_user(self.mansoura_keeper)
        receipt.location_dest_id = elsewhere
        with self.assertRaisesRegex(UserError, 'داخل محل المنصورة'):
            transfer.with_user(self.mansoura_keeper).action_receive()
        self.assertEqual(transfer.state, 'sent')
        self._assert_goods(4, 6, 0)

    def test_another_unit_on_the_picking(self):
        """الإذن بالعلبة والتحويل بالقطعة: علبتان خرجتا هما 10 قطع في التحويل."""
        box = self.env['uom.uom'].create(
            {'name': 'علبة 5', 'relative_factor': 5, 'relative_uom_id': self.unit.id})
        self.product.uom_ids = box
        transfer = self._approved(10)

        def in_boxes(warehouse, qty):
            picking = self._picking(transfer, warehouse).filtered(lambda picking: picking.state != 'done')
            picking.move_ids.write({'uom_id': box.id, 'product_uom_qty': qty})
            picking.move_ids.quantity = qty
            return picking

        picking = in_boxes(self.cairo_store, 2).with_user(self.cairo_keeper)
        # عميل أخذ قطعة من المخزن: لا تكفي علبتان.
        self._stock(self.cairo_store, -1)
        with self.assertRaisesRegex(UserError, 'المطلوب 10 .*والمتاح 9'):
            picking.button_validate()
        self._stock(self.cairo_store, 1)
        picking.button_validate()
        self.assertEqual((transfer.state, transfer.line_ids.sent_qty), ('sent', 10))
        in_boxes(self.mansoura_shop, 1).with_user(self.mansoura_keeper).button_validate()
        self.assertEqual((transfer.state, transfer.line_ids.received_qty), ('difference', 5))
        self._assert_goods(0, 5, 5)
        # ومن شاشة التحويل: يكتب بالقطعة، ويتحرك الإذن بالعلبة.
        transfer.with_user(self.mansoura_keeper).action_receive_rest()
        in_boxes(self.mansoura_shop, 1)
        transfer.with_user(self.mansoura_keeper).action_receive()
        self.assertEqual((transfer.state, transfer.line_ids.received_qty), ('done', 10))
        self._assert_goods(0, 0, 10)

    def test_warehouse_screen_does_not_break_the_transfer(self):
        transfer = self._approved(6)
        picking = self._picking(transfer, self.cairo_store).with_user(self.cairo_keeper)
        with self.assertRaisesRegex(UserError, 'ألغِ التحويل نفسه'):
            picking.action_cancel()
        with self.assertRaisesRegex(UserError, 'ألغِ التحويل نفسه'):
            picking.with_user(self.admin).unlink()
        picking.move_ids.quantity = 7
        with self.assertRaisesRegex(ValidationError, 'الخارج'):
            picking.button_validate()
        picking.move_ids.quantity = 6
        sugar = self._product('سكر 1 كيلو')
        self._stock(self.cairo_store, 5, sugar)
        extra = self.env['stock.move'].create({
            'picking_id': picking.id, 'product_id': sugar.id, 'product_uom_qty': 1, 'uom_id': sugar.uom_id.id,
            'location_id': picking.location_id.id, 'location_dest_id': picking.location_dest_id.id})
        extra._action_confirm()
        extra.quantity = 1
        with self.assertRaisesRegex(UserError, 'ليست في التحويل .*سكر'):
            picking.button_validate()
        extra._action_cancel()
        picking.button_validate()
        self.assertEqual(transfer.state, 'sent')
        with self.assertRaisesRegex(UserError, 'تحويلًا بالعكس'):
            picking.action_return()

    def test_validate_with_other_pickings(self):
        """تصديق إذن عميل وإذن تحويل معًا: كل منهما كما لو كان وحده."""
        order = self._order(self.wholesale, qty=3, user=self.manager)
        order.warehouse_id = self.cairo_store
        order.action_confirm()
        transfer = self._approved(6)
        delivery = order.sudo().picking_ids
        both = delivery | self._picking(transfer, self.cairo_store)
        both.move_ids.picked = True
        both.with_user(self.storekeeper).sudo().button_validate()
        self.assertEqual((delivery.state, transfer.state), ('done', 'sent'))
        self._assert_goods(1, 6, 0)

    def test_odoo_resupply_does_not_receive_twice(self):
        """العميل يستخدم أيضًا "تموين المخازن من بعضها" على نفس الصنف."""
        self.mansoura_shop.resupply_wh_ids = self.cairo_store
        self.product.route_ids = self.mansoura_shop.resupply_route_ids
        transfer = self._sent(6)
        self.assertEqual(
            self.env['stock.move'].search_count([
                ('product_id', '=', self.product.id), ('location_id', '=', self.transit.id)]), 1)
        self.assertEqual(self._picking(transfer, self.mansoura_shop).state, 'assigned')
