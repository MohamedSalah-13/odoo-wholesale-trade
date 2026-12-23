/** @odoo-module **/
// قواعد البيع قبل إتمام الدفع: لا بيع تحت التكلفة، ولا بيع آجل فوق حد الائتمان.
// الكاشير يُمنع، ومدير نقطة البيع يُسأل ثم يُسجَّل قراره في الطلب.

import { patch } from "@web/core/utils/patch";
import { floatIsZero } from "@web/core/utils/numbers";
import { ConnectionLostError } from "@web/core/network/rpc";
import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { ask } from "@point_of_sale/app/store/make_awaitable_dialog";
import { PaymentScreen } from "@point_of_sale/app/screens/payment_screen/payment_screen";

patch(PaymentScreen.prototype, {
    async _isOrderValid() {
        return (await super._isOrderValid(...arguments)) && (await this._checkWholesaleRules());
    },

    async _checkWholesaleRules() {
        const problems = [this._getBelowCostProblem(), await this._getCreditProblem()].filter(Boolean);
        if (!problems.length) {
            return true;
        }
        const body = problems.join("\n");
        if (this.pos.get_cashier()._role === "manager") {
            return await ask(this.dialog, {
                title: "موافقة المدير",
                body,
                confirmLabel: "متابعة البيع",
                cancelLabel: "رجوع",
            });
        }
        this.dialog.add(AlertDialog, {
            title: "لا يمكن إتمام البيع",
            body: body + "\nاطلب من مدير نقطة البيع إتمامه.",
        });
        return false;
    },

    _getBelowCostProblem() {
        const names = this.currentOrder.lines
            .filter((line) => {
                const cost = line.product_id.standard_price;
                const isCombo = line.combo_parent_id || line.combo_line_ids?.length;
                // سعر أمر البيع المؤكد وافق عليه مدير المبيعات من قبل.
                const isApproved = line.sale_order_origin_id?.state === "sale";
                if (line.qty <= 0 || !cost || isCombo || isApproved) {
                    return false;
                }
                // سعر الوحدة بعد الخصم وقبل الضريبة.
                const difference = line.get_all_prices(1).priceWithoutTax - cost;
                return difference < 0 && !floatIsZero(difference, this.pos.currency.decimal_places);
            })
            .map((line) => line.product_id.display_name);
        return names.length && `أصناف سعرها أقل من التكلفة: ${[...new Set(names)].join("، ")}`;
    },

    async _getCreditProblem() {
        const amount = this.currentOrder.payment_ids
            .filter((payment) => payment.payment_method_id.type === "pay_later")
            .reduce((total, payment) => total + payment.amount, 0);
        const partner = this.currentOrder.get_partner();
        // أوامر البيع التي يحصّلها الكاشير، وقيمة سطور كل منها في هذا الطلب.
        const settled = new Map();
        for (const line of this.currentOrder.lines) {
            const saleOrder = line.sale_order_origin_id;
            if (saleOrder) {
                settled.set(saleOrder, (settled.get(saleOrder) || 0) + line.get_price_with_tax());
            }
        }
        // عرض سعر دُفع جزء منه: يتأكد كله، والباقي يصبح دينًا.
        const leavesDebt = [...settled].some(
            ([saleOrder, paid]) =>
                ["draft", "sent"].includes(saleOrder.state) && saleOrder.amount_total > paid
        );
        if (!partner || (amount <= 0 && !leavesDebt)) {
            return false;
        }
        try {
            // الرصيد يتغير من أكثر من جهاز، لذلك نسأل السيرفر ولا نعتمد على نسخة المتصفح.
            return await this.pos.data.call("res.partner", "get_pos_credit_problem", [
                [partner.id],
                amount,
                this.pos.config.id,
                [...settled].map(([saleOrder, paid]) => [saleOrder.id, paid]),
                this.currentOrder.uuid,
            ]);
        } catch (error) {
            if (error instanceof ConnectionLostError) {
                return "لا يوجد اتصال بالسيرفر، فلا يمكن التأكد من حد ائتمان العميل.";
            }
            throw error;
        }
    },
});
