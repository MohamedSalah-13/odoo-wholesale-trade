from itertools import pairwise

from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.fields import Command

# ما بعد الطلب يحرّك بضاعة، فهو لأمين المخزن أو مدير المبيعات. أما الطلب فيكتبه البائع أيضًا.
STAFF_GROUPS = ('stock.group_stock_user', 'sales_team.group_sale_manager')
# ما يُكتب في كل مرحلة: في التحويل نفسه، وفي سطوره. ومن لا يجد مرحلته هنا فقد انتهى التحويل.
WRITABLE = {
    'draft': ({'warehouse_id', 'dest_warehouse_id', 'note'}, {'product_id', 'uom_id', 'qty', 'sequence'}),
    'requested': ({'warehouse_id', 'refuse_reason'}, {'approved_qty'}),
    'approved': (set(), {'sent_qty'}),
    'sent': (set(), {'received_qty', 'reason'}),
    'difference': (set(), {'returned_qty', 'reason'}),
}


class BranchTransfer(models.Model):
    """بضاعة تنتقل من فرع إلى فرع: طلب، ثم موافقة الفرع الذي عنده البضاعة، ثم خروجها، ثم استلامها.
    البضاعة بين الخروج والاستلام في موقع أودو "بين المخازن": ليست عند أي فرع، لكنها ما زالت ملك الشركة.
    """

    _name = 'wholesale.branch.transfer'
    _description = 'تحويل بين الفروع'
    _inherit = ['mail.thread']
    _order = 'id desc'
    _check_company_auto = True

    name = fields.Char('الرقم', default='جديد', readonly=True, copy=False)
    company_id = fields.Many2one(
        'res.company', 'الشركة', required=True, readonly=True, default=lambda self: self.env.company)
    warehouse_id = fields.Many2one(
        'stock.warehouse', 'من مخزن', required=True, check_company=True, tracking=True,
        domain="[('company_id', '=', company_id), ('branch_id', '!=', False)]")
    dest_warehouse_id = fields.Many2one(
        'stock.warehouse', 'إلى مخزن', required=True, check_company=True, tracking=True,
        domain="[('company_id', '=', company_id), ('branch_id', '!=', False)]",
        default=lambda self: self._default_dest_warehouse_id())
    branch_id = fields.Many2one(
        related='warehouse_id.branch_id', string='الفرع المرسل', store=True, index='btree_not_null')
    dest_branch_id = fields.Many2one(
        related='dest_warehouse_id.branch_id', string='الفرع المستلم', store=True, index='btree_not_null')
    state = fields.Selection([
        ('draft', 'مسودة'),
        ('requested', 'ينتظر الموافقة'),
        ('approved', 'ينتظر الإرسال'),
        ('sent', 'في الطريق'),
        ('difference', 'فرق ينتظر التسوية'),
        ('done', 'تم'),
        ('cancel', 'ملغي'),
    ], 'الحالة', default='draft', required=True, readonly=True, copy=False, tracking=True)
    line_ids = fields.One2many('wholesale.branch.transfer.line', 'transfer_id', 'الأصناف', copy=True)
    note = fields.Text('ملاحظات')
    refuse_reason = fields.Char('سبب الرفض', copy=False, tracking=True)
    picking_ids = fields.One2many('stock.picking', 'branch_transfer_id', 'أذون المخزن')
    has_difference = fields.Boolean(compute='_compute_has_difference')
    # للشاشة: هل المستخدم من هذا الفرع؟ والفحص نفسه في _check_turn.
    is_sender = fields.Boolean(compute='_compute_sides')
    is_receiver = fields.Boolean(compute='_compute_sides')

    def _default_dest_warehouse_id(self):
        warehouse = self.env.user._get_default_warehouse_id()
        return warehouse if warehouse.sudo().branch_id else False

    @api.depends('line_ids.difference_qty')
    def _compute_has_difference(self):
        for transfer in self:
            transfer.has_difference = any(transfer.line_ids.mapped('difference_qty'))

    @api.depends('branch_id', 'dest_branch_id')
    @api.depends_context('uid')
    def _compute_sides(self):
        everywhere = self.env.user._sees_all_branches()
        branches = self.env.user.sudo().branch_ids
        for transfer in self:
            transfer.is_sender = everywhere or transfer.branch_id in branches
            transfer.is_receiver = everywhere or transfer.dest_branch_id in branches

    @api.constrains('warehouse_id', 'dest_warehouse_id')
    def _check_two_branches(self):
        for transfer in self:
            if not transfer.branch_id or not transfer.dest_branch_id:
                raise ValidationError('اختر مخزنين لكل منهما فرع. والمخزن الرئيسي نفسه يمكن أن يكون فرعًا.')
            if transfer.branch_id == transfer.dest_branch_id:
                raise ValidationError(
                    'المخزنان في فرع واحد: %s. النقل داخل الفرع من شاشة التحويلات الداخلية.' % transfer.branch_id.name)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            self._check_writable('draft', 0, set().union(*vals_list) - {'company_id', 'line_ids'})
        for vals in vals_list:
            vals['name'] = self.env['ir.sequence'].next_by_code(self._name)
        return super().create(vals_list)

    def write(self, vals):
        if self.env.su:
            return super().write(vals)
        for transfer in self:
            changed = transfer._check_writable(transfer.state, 0, vals)
            if changed:
                transfer._check_turn(transfer.state)
            if transfer.state == 'requested' and 'warehouse_id' in changed \
                    and self.env['stock.warehouse'].browse(vals['warehouse_id']).branch_id != transfer.branch_id:
                raise UserError('الطلب من فرع %s. اختر مخزنًا من مخازنه.' % transfer.branch_id.name)
        return super().write(vals)

    @api.model
    def _check_writable(self, state, level, names):
        """يمنع كتابة خانة في غير مرحلتها، فلا تختلف الأرقام عن البضاعة التي تحركت فعلًا.
        level: مكان الخانات في WRITABLE. ويعيد الخانات التي تخصّنا من names، بلا خانات الرسائل.
        """
        model = self if level == 0 else self.line_ids
        names = {name for name in names if model._fields[name]._module == 'wholesale_branch'} - {'line_ids'}
        wrong = names - WRITABLE.get(state, (set(), set()))[level]
        if wrong:
            raise UserError('لا تُكتب هذه الخانة في مرحلة "%s": %s.' % (
                dict(self._fields['state'].selection)[state],
                '، '.join(sorted(model._fields[name].string for name in wrong))))
        return names

    @api.ondelete(at_uninstall=False)
    def _unlink_only_draft(self):
        if any(transfer.state != 'draft' for transfer in self):
            raise UserError('لا يُحذف إلا التحويل المسودة. ألغِ التحويل بدل حذفه، ليبقى سجله.')

    # الخطوات

    def _check_turn(self, *states):
        """الخطوة في وقتها، ومن الفرع الذي يقوم بها. states: المراحل التي تصلح فيها."""
        self._check_state(*states)
        # المسودة يكتبها أي من الفرعين، وقاعدة الصلاحية تمنع غيرهما.
        if self.state == 'sent':
            self._check_side(self.dest_branch_id, self.is_receiver)
        elif self.state != 'draft':
            self._check_side(self.branch_id, self.is_sender)

    def _check_state(self, *states):
        self.ensure_one()
        self.check_access('write')           # المحاسب والكاشير يريان التحويل فقط، والخطوات تُحفظ بـ sudo
        if self.state not in states:
            raise UserError('التحويل %s حالته الآن: %s. أعد فتحه لترى آخر ما تم.' % (
                self.name, dict(self._fields['state'].selection)[self.state]))

    def _check_side(self, branch, is_mine):
        if not is_mine:
            raise UserError('هذه الخطوة لفرع %s.' % branch.name)
        self._check_staff(branch)

    def _check_staff(self, branch):
        if not any(self.env.user.has_group(group) for group in STAFF_GROUPS):
            raise UserError('هذه الخطوة لأمين مخزن فرع %s، أو لمدير المبيعات.' % branch.name)

    def action_request(self):
        self._check_turn('draft')
        if not self.line_ids:
            raise UserError('أضف صنفًا واحدًا على الأقل.')
        for line in self.sudo().line_ids:
            line.approved_qty = line.qty     # يقلله الفرع المرسل لو لا يكفي عنده
        self.sudo().state = 'requested'

    def action_draft(self):
        """صاحب الطلب يصحح خطأ فيه قبل الموافقة عليه."""
        self._check_state('requested')
        self.sudo().line_ids.approved_qty = 0
        self.sudo().state = 'draft'

    def action_approve(self):
        self._check_turn('requested')
        transfer = self.sudo()
        lines = transfer.line_ids.filtered('approved_qty')
        if not lines:
            raise UserError('الكمية الموافق عليها صفر في كل الأصناف. اكتب كمية، أو ارفض الطلب.')
        transfer._check_enough(
            'الموافقة على التحويل', 'المتاح في فرع %s' % transfer.branch_id.name,
            {line: line.approved_qty for line in lines}, transfer.branch_id._get_free_qty)
        for line in lines:
            line.sent_qty = line.approved_qty
        # من الآن هذه الكمية محجوزة، فلا يبيعها الفرع المرسل.
        transfer._create_picking(transfer.warehouse_id.out_type_id, 'approved_qty')
        transfer.state = 'approved'

    def action_refuse(self):
        self._check_turn('requested')
        if not self.refuse_reason:
            raise UserError('اكتب سبب الرفض أولًا، ليعرفه من طلب البضاعة.')
        self.sudo().state = 'cancel'

    def action_cancel(self):
        """قبل خروج البضاعة فقط. بعدها يسجّل الفرع المستلم ما وصله، ولو كان صفرًا."""
        self.ensure_one()
        self.check_access('write')
        if self.state not in ('draft', 'requested', 'approved'):
            raise UserError('خرجت بضاعة هذا التحويل. لو رجعت، يسجّل الفرع المستلم أنه استلم صفرًا، ثم يُسوّى الفرق.')
        if self.state != 'draft' and not self.is_receiver:
            self._check_staff(self.branch_id)
        self.sudo()._get_open_picking().action_cancel()
        self.sudo().state = 'cancel'

    def action_send(self):
        self._check_turn('approved')
        if not any(self.line_ids.mapped('sent_qty')):
            raise UserError('الكمية الخارجة صفر في كل الأصناف. اكتب ما خرج، أو ألغِ التحويل.')
        transfer = self.sudo()
        return transfer._validate_picking({line: line.sent_qty for line in transfer.line_ids})

    def action_receive(self):
        self._check_turn('sent')
        self._check_reasons()
        transfer = self.sudo()
        arrived = {
            line: line.uom_id.round(line.received_qty - line._get_received_qty()) for line in transfer.line_ids}
        for line, qty in arrived.items():
            if qty < 0:
                raise UserError('%s: استلمت من قبل %.12g، فلا تكتب أقل منها.' % (
                    line.product_id.display_name, line._get_received_qty()))
        if any(arrived.values()):
            return transfer._validate_picking(arrived)
        # لم يصل شيء: أودو لا يصدّق إذنًا كله أصفار.
        transfer._get_open_picking().action_cancel()
        transfer._close_receipt()

    def action_receive_rest(self):
        """وصل الباقي متأخرًا، أو أخطأ المستلم في العدّ: يعود ما بقي "في الطريق" ليستلمه."""
        self._check_state('difference')
        self._check_side(self.dest_branch_id, self.is_receiver)
        transfer = self.sudo()
        transfer._create_picking(transfer.dest_warehouse_id.in_type_id, 'difference_qty')
        for line in transfer.line_ids:
            line.write({'received_qty': line.sent_qty, 'returned_qty': 0})
        transfer.state = 'sent'

    def action_settle(self):
        """ما لم يصل إما وُجد عند الفرع المرسل فيرجع إلى مخزنه، أو ضاع فيخرج من مخزون الشركة."""
        self._check_turn('difference')
        self._check_reasons()
        lost = self.line_ids.filtered('lost_qty')
        if lost and not self.env.user.has_group('sales_team.group_sale_manager'):
            raise UserError('\n'.join([
                'تسجيل الخسارة لمدير المبيعات:', *(line._describe(line.lost_qty) for line in lost),
                'لو وجدت البضاعة في مخزنك، اكتب كميتها في "رجع إلى المرسل".']))
        transfer = self.sudo()
        for line in transfer.line_ids:
            line._take_out_of_transit(line.returned_qty, transfer.warehouse_id.lot_stock_id)
            line._take_out_of_transit(
                line.lost_qty, line.product_id.with_company(transfer.company_id).property_stock_inventory)
        transfer.state = 'done'

    def action_view_pickings(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': 'أذون المخزن', 'res_model': 'stock.picking',
            'view_mode': 'list,form', 'domain': [('branch_transfer_id', '=', self.id)], 'context': {'create': False},
        }

    # الفحوصات

    def _check_reasons(self):
        for line in self.line_ids:
            if line.difference_qty and not line.reason:
                raise UserError('اكتب سبب الفرق: %s' % line._describe(line.difference_qty))

    def _check_enough(self, action, place, wanted, get_available):
        """ما لا يكفي يمنع أمين المخزن، ويسمح لمدير المبيعات مع ملاحظة في السجل، مثل أمر البيع.
        wanted: {السطر: الكمية}. get_available: تعيد المتاح من الصنف بوحدته.
        """
        missing = []
        for line, qty in wanted.items():
            product = line.product_id
            qty = line.uom_id._compute_quantity(qty, product.uom_id)
            available = max(get_available(product), 0.0)
            if product.is_storable and product.uom_id.compare(qty, available) > 0:
                missing.append(self.env['sale.order']._describe_missing(product, qty, available, ()))
        if not missing:
            return
        problem = 'أكبر من %s: %s' % (place, '، '.join(missing))
        if not self.env.user.has_group('sales_team.group_sale_manager'):
            raise UserError('لا يمكن %s %s، فالكمية %s\nقلّل الكمية، أو اطلب ذلك من مدير المبيعات.' % (
                action, self.name, problem))
        self._message_log(body=Markup('%s بصلاحية المدير، والكمية %s') % (action, problem))

    # حركة البضاعة. تُستدعى كلها بـ sudo بعد فحص المستخدم: البائع ومدير المبيعات قد لا يملكان صلاحية المخزن.

    def _get_transit_location(self):
        company = self.company_id
        if not company.internal_transit_location_id:
            company._create_transit_location()
        location = company.internal_transit_location_id
        if not location.active:
            location.active = True           # أودو يتركه مؤرشفًا حتى أول استخدام
        return location

    def _get_open_picking(self):
        return self.picking_ids.filtered(lambda picking: picking.state not in ('done', 'cancel'))

    def _create_picking(self, picking_type, qty_field):
        """إذن الخروج من المرسل، أو إذن الاستلام في المستلم. كل فرع يرى إذنه في شاشة مخزنه.
        بلا جهة اتصال: لو كُتب فيه عنوان المخزن المستلم، يفتح "تموين المخازن" في أودو إذن استلام ثانيًا.
        """
        transit = self._get_transit_location()
        stock = picking_type.warehouse_id.lot_stock_id
        locations = {'location_id': stock.id, 'location_dest_id': transit.id}
        if picking_type.code == 'incoming':
            locations = {'location_id': transit.id, 'location_dest_id': stock.id}
        picking = self.env['stock.picking'].create({
            'picking_type_id': picking_type.id,
            'company_id': self.company_id.id,
            'origin': self.name,
            'branch_transfer_id': self.id,
            **locations,
            'move_ids': [Command.create({
                'product_id': line.product_id.id,
                'uom_id': line.uom_id.id,
                'product_uom_qty': line[qty_field],
                'company_id': self.company_id.id,
                'branch_transfer_line_id': line.id,
                # نفس ما خرج هو ما يُستلم، بأرقام التشغيل (Lots) نفسها.
                'move_orig_ids': [Command.set(line._get_sent_move().ids)],
                **locations,
            }) for line in self.line_ids if line[qty_field]],
        })
        picking.action_confirm()
        picking.action_assign()
        return picking

    def _validate_picking(self, quantities):
        picking = self._get_open_picking()
        for move in picking.move_ids:
            line = move.branch_transfer_line_id
            # DOWN: وحدة الإذن قد تختلف، فلا يزيد التقريب عما كُتب هنا.
            move.quantity = line.uom_id._compute_quantity(
                quantities.get(line, 0.0), move.uom_id, rounding_method='DOWN')
            move.picked = True
        return picking.button_validate()

    def _before_goods_move(self, picking):
        """قبل تصديق الإذن، من هنا أو من شاشة المخزن."""
        self.ensure_one()
        moves = picking.move_ids.filtered('quantity')
        extra = moves.filtered(lambda move: not move.branch_transfer_line_id)
        if extra:
            raise UserError('أصناف ليست في التحويل %s: %s. احذفها من الإذن، واكتب لها تحويلًا آخر.' % (
                self.name, '، '.join(extra.product_id.mapped('display_name'))))
        self._check_places(picking, moves)
        if self.state == 'approved':
            stock = self.warehouse_id.lot_stock_id
            self._check_enough(
                'إرسال التحويل', 'الموجود في %s' % self.warehouse_id.name,
                {line: line._sum_moves(moves) for line in moves.branch_transfer_line_id},
                lambda product: product.with_context(location=stock.id).qty_available)

    def _check_places(self, picking, moves):
        """أمين المخزن يختار رفًا داخل مخزنه، ولا يختار مخزنًا آخر: التحويل لن يعرف أين ذهبت البضاعة."""
        transit = self._get_transit_location()
        if self.state == 'approved':
            warehouse, source, dest = self.warehouse_id, self.warehouse_id.view_location_id, transit
        else:
            warehouse, source, dest = self.dest_warehouse_id, transit, self.dest_warehouse_id.view_location_id
        for record in (*moves, *moves.move_line_ids.filtered('quantity')):
            if not record.location_id._child_of(source) or not record.location_dest_id._child_of(dest):
                raise UserError(
                    'تغيّر المكان في الإذن %s: من %s إلى %s. اختر مكانًا داخل %s، واترك مكان الطريق (%s) كما كان.' % (
                        picking.name, record.location_id.display_name, record.location_dest_id.display_name,
                        warehouse.name, transit.display_name))

    def _after_goods_move(self, picking):
        """التحويل يتبع البضاعة: سواء ضغط المستخدم الزر هنا، أو صدّق الإذن من شاشة المخزن."""
        self.ensure_one()
        if self.state == 'approved':
            for line in self.line_ids:
                line.sent_qty = line.received_qty = line._sum_moves(line._get_sent_move())
            self._create_picking(self.dest_warehouse_id.in_type_id, 'sent_qty')
            self.state = 'sent'
        elif self.state == 'sent':
            for line in self.line_ids:
                line.received_qty = line._get_received_qty()
            self._close_receipt()

    def _close_receipt(self):
        self.state = 'difference' if self.has_difference else 'done'


class BranchTransferLine(models.Model):
    _name = 'wholesale.branch.transfer.line'
    _description = 'صنف في تحويل بين الفروع'
    _order = 'transfer_id, sequence, id'
    _check_company_auto = True

    transfer_id = fields.Many2one(
        'wholesale.branch.transfer', 'التحويل', required=True, index=True, ondelete='cascade')
    company_id = fields.Many2one(related='transfer_id.company_id')
    sequence = fields.Integer(default=10)
    # صنف لا تُتابع كميته لا يُعرف ما خرج منه وما وصل.
    product_id = fields.Many2one(
        'product.product', 'الصنف', required=True, check_company=True, domain=[('is_storable', '=', True)])
    allowed_uom_ids = fields.Many2many('uom.uom', compute='_compute_allowed_uom_ids')
    uom_id = fields.Many2one(
        'uom.uom', 'الوحدة', required=True, compute='_compute_uom_id', store=True, readonly=False, precompute=True,
        domain="[('id', 'in', allowed_uom_ids)]", ondelete='restrict')
    available_qty = fields.Float('المتاح عند المرسل', compute='_compute_available_qty', digits='Product Unit')
    qty = fields.Float('المطلوب', default=1, required=True, digits='Product Unit')
    approved_qty = fields.Float('الموافق عليه', copy=False, digits='Product Unit')
    sent_qty = fields.Float('الخارج', copy=False, digits='Product Unit')
    received_qty = fields.Float('المستلم', copy=False, digits='Product Unit')
    difference_qty = fields.Float('الفرق', compute='_compute_difference', store=True, digits='Product Unit')
    returned_qty = fields.Float('رجع إلى المرسل', copy=False, digits='Product Unit')
    lost_qty = fields.Float('خسارة', compute='_compute_difference', store=True, digits='Product Unit')
    reason = fields.Char('سبب الفرق', copy=False)

    _product_uniq = models.Constraint(
        'unique(transfer_id, product_id)', 'الصنف مكرر في التحويل. اجمع كميته في سطر واحد.')

    @api.depends('product_id')
    def _compute_allowed_uom_ids(self):
        for line in self:
            line.allowed_uom_ids = line.product_id._get_available_uoms()

    @api.depends('product_id')
    def _compute_uom_id(self):
        for line in self:
            line.uom_id = line.product_id.uom_id

    @api.depends('product_id', 'uom_id', 'transfer_id.branch_id', 'transfer_id.state')
    def _compute_available_qty(self):
        for line in self:
            # sudo: كميات المخزون يراها كل الفروع، ومن يطلب يحتاج أن يعرف هل يوجد ما يطلبه.
            branch, product = line.transfer_id.branch_id.sudo(), line.product_id.sudo()
            available = 0.0
            if branch and product and line.transfer_id.state in ('draft', 'requested'):
                # DOWN: 10 قطع أقل من دستة، فلا تظهر أكبر مما هي.
                available = product.uom_id._compute_quantity(
                    branch._get_free_qty(product), line.uom_id, rounding_method='DOWN')
            line.available_qty = max(available, 0.0)

    @api.depends('sent_qty', 'received_qty', 'returned_qty', 'uom_id', 'transfer_id.state')
    def _compute_difference(self):
        for line in self:
            arrived = line.transfer_id.state in ('sent', 'difference', 'done')
            line.difference_qty = line.uom_id.round(line.sent_qty - line.received_qty) if arrived else 0.0
            line.lost_qty = line.uom_id.round(line.difference_qty - line.returned_qty)

    @api.constrains('qty', 'approved_qty', 'sent_qty', 'received_qty', 'returned_qty')
    def _check_quantities(self):
        """كل مرحلة لا تزيد عن التي قبلها: ما وصل زائدًا لا يُعرف من أين خرج."""
        for line in self:
            if line.uom_id.compare(line.qty, 0) <= 0:
                raise ValidationError('%s: اكتب كمية أكبر من صفر.' % line.product_id.display_name)
            for before, after in pairwise(('qty', 'approved_qty', 'sent_qty', 'received_qty')):
                line._check_not_more(after, line[before], self._fields[before].string)
            line._check_not_more('returned_qty', line.sent_qty - line.received_qty, self._fields['difference_qty'].string)

    def _check_not_more(self, name, limit, limit_name):
        if self[name] < 0 or self.uom_id.compare(self[name], limit) > 0:
            raise ValidationError('%s: %s (%.12g) يجب أن يكون بين صفر و%s (%.12g).' % (
                self.product_id.display_name, self._fields[name].string, self[name], limit_name, limit))

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        if not self.env.su:
            for transfer in lines.transfer_id:
                transfer._check_writable(transfer.state, 1, set().union(*vals_list) - {'transfer_id'})
                transfer._check_turn('draft')
        return lines

    def write(self, vals):
        if not self.env.su:
            for transfer in self.transfer_id:
                transfer._check_writable(transfer.state, 1, vals)
                transfer._check_turn(transfer.state)
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_only_draft(self):
        if any(line.transfer_id.state != 'draft' for line in self):
            raise UserError('لا يُحذف صنف بعد إرسال الطلب. اكتب كميته صفرًا.')

    def _describe(self, qty):
        return '%s (%.12g %s)' % (self.product_id.display_name, qty, self.uom_id.name)

    def _get_moves_into(self, location):
        """ما تم من حركات هذا السطر إلى هذا المكان أو رف داخله."""
        return self.env['stock.move'].search([
            ('branch_transfer_line_id', '=', self.id), ('state', '=', 'done'),
            ('location_dest_id', 'child_of', location.id)])

    def _get_sent_move(self):
        return self._get_moves_into(self.company_id.internal_transit_location_id)

    def _get_received_qty(self):
        """ما دخل مخزن الفرع المستلم، ولو على دفعتين."""
        return self._sum_moves(self._get_moves_into(self.transfer_id.dest_warehouse_id.view_location_id))

    def _sum_moves(self, moves):
        """كمية هذا السطر في الحركات، بوحدة التحويل. في الإذن قد تُكتب بالكرتونة."""
        moves = moves.filtered(lambda move: move.branch_transfer_line_id == self)
        return self.uom_id.round(sum(
            move.uom_id._compute_quantity(move.quantity, self.uom_id, round=False) for move in moves))

    def _take_out_of_transit(self, qty, location):
        """ما لم يصل لا يبقى معلقًا في الطريق."""
        self.ensure_one()
        if not qty:
            return
        name = self.transfer_id.name
        move = self.env['stock.move'].create({
            'product_id': self.product_id.id,
            'uom_id': self.uom_id.id,
            'product_uom_qty': qty,
            'location_id': self.company_id.internal_transit_location_id.id,
            'location_dest_id': location.id,
            'company_id': self.company_id.id,
            'origin': name,
            'reference': name,
            'branch_transfer_line_id': self.id,
            'move_orig_ids': [Command.set(self._get_sent_move().ids)],
        })
        move._action_confirm(merge=False)
        move._action_assign()
        move.quantity = qty
        move.picked = True
        move._action_done()
