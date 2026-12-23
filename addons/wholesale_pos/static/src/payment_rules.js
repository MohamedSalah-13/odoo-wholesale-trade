/** @odoo-module **/
// قواعد البيع قبل إتمام الدفع: لا بيع تحت التكلفة، ولا بيع آجل فوق حد الائتمان.
// الكاشير يُمنع، ومدير نقطة البيع يُسأل ثم يُسجَّل قراره في الطلب.

import { patch } from "@web/core/utils/patch";
import { floatIsZero } from "@web/core/utils/numbers";
import { ConnectionLostError } from "@web/core/network/rpc";
import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { ask } from "@point_of_sale/app/store/make_awaitable_dialog";
import { PaymentScreen } from "@point_of_sale/app/screens/payment_screen/payment_screen";

const isCombo = (line) => line.combo_parent_id || line.combo_line_ids?.length;

patch(PaymentScreen.prototype, {
    async _isOrderValid() {
        return (await super._isOrderValid(...arguments)) && (await this._checkWholesaleRules());
    },

    async _checkWholesaleRules() {
        const problems = [
            this._getBelowCostProblem(),
            await this._getSaleOrdersProblem(),
            await this._getCreditProblem(),
        ].filter(Boolean);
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
                // سطور أوامر البيع يفحصها السيرفر في _getSaleOrdersProblem.
                if (line.qty <= 0 || !cost || isCombo(line) || line.sale_order_line_id) {
                    return false;
                }
                // سعر الوحدة بعد الخصم وقبل الضريبة.
                const difference = line.get_all_prices(1).priceWithoutTax - cost;
                return difference < 0 && !floatIsZero(difference, this.pos.currency.decimal_places);
            })
            .map((line) => line.product_id.display_name);
        return names.length && `أصناف سعرها أقل من التكلفة: ${[...new Set(names)].join("، ")}`;
    },

    // الرصيد وعروض الأسعار تتغير من أكثر من جهاز، لذلك نسأل السيرفر ولا نعتمد على نسخة المتصفح.
    async _askServer(model, method, args, offlineProblem) {
        try {
            return await this.pos.data.call(model, method, args);
        } catch (error) {
            if (error instanceof ConnectionLostError) {
                return offlineProblem;
            }
            throw error;
        }
    },

    // السيرفر يعرف ما وافق عليه مدير المبيعات، وخصم الطلب، وأصناف عرض السعر الذي دُفع منه عربون فقط.
    async _getSaleOrdersProblem() {
        const lines = this.currentOrder.lines.filter((line) => line.sale_order_origin_id);
        if (!lines.length) {
            return false;
        }
        return await this._askServer(
            "sale.order",
            "get_pos_below_cost_problem",
            [
                [...new Set(lines.map((line) => line.sale_order_origin_id.id))],
                lines
                    .filter((line) => line.sale_order_line_id && !isCombo(line))
                    .map((line) => [line.sale_order_line_id.id, line.qty, line.get_price_without_tax()]),
            ],
            "لا يوجد اتصال بالسيرفر، فلا يمكن التأكد من أسعار أمر البيع."
        );
    },

    async _getCreditProblem() {
        const amount = this.currentOrder.payment_ids
            .filter((payment) => payment.payment_method_id.type === "pay_later")
            .reduce((total, payment) => total + payment.amount, 0);
        const partner = this.currentOrder.get_partner();
        const settledLines = this.currentOrder.lines.filter((line) => line.sale_order_origin_id);
        // عرض السعر يتأكد كله بعد الدفع، وما بقي منه يصبح دينًا على صاحبه.
        const hasQuotation = settledLines.some((line) =>
            ["draft", "sent"].includes(line.sale_order_origin_id.state)
        );
        if (amount <= 0 && !hasQuotation) {
            return false;
        }
        return await this._askServer(
            "res.partner",
            "get_pos_credit_problem",
            [
                partner ? [partner.id] : [],
                amount,
                this.pos.config.id,
                settledLines.map((line) => [
                    line.sale_order_origin_id.id,
                    line.sale_order_line_id?.id || false,
                    line.qty,
                    line.get_price_with_tax(),
                ]),
            ],
            "لا يوجد اتصال بالسيرفر، فلا يمكن التأكد من حد ائتمان العميل."
        );
    },
});
