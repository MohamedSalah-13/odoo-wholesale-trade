// خطوات الكاشير في الشاشة. يشغّلها tests/test_checkout_screen.py في متصفح حقيقي، ثم يراجع ما وصل للسيرفر.
// نستخدم خطوات أودو الجاهزة (ProductScreen وغيرها)، فلو غيّر أودو شكل الشاشة غيّرها معه.
// الأسعار من tests/common.py. الزيت: التكلفة 70، القطاعي 100، نص الجملة 90، الجملة 80.

/* global posmodel */

import { registry } from "@web/core/registry";
import { delay } from "@web/core/utils/concurrency";
import * as Dialog from "@point_of_sale/../tests/generic_helpers/dialog_util";
import * as Offline from "@point_of_sale/../tests/generic_helpers/offline_util";
import * as Order from "@point_of_sale/../tests/generic_helpers/order_widget_util";
import * as Chrome from "@point_of_sale/../tests/pos/tours/utils/chrome_util";
import * as Combo from "@point_of_sale/../tests/pos/tours/utils/combo_popup_util";
import * as FeedbackScreen from "@point_of_sale/../tests/pos/tours/utils/feedback_screen_util";
import * as PaymentScreen from "@point_of_sale/../tests/pos/tours/utils/payment_screen_util";
import * as ProductConfigurator from "@point_of_sale/../tests/pos/tours/utils/product_configurator_util";
import * as ProductScreen from "@point_of_sale/../tests/pos/tours/utils/product_screen_util";
import * as TicketScreen from "@point_of_sale/../tests/pos/tours/utils/ticket_screen_util";
import * as PosSale from "@pos_sale/../tests/tours/utils/pos_sale_utils";
import * as Lots from "@pos_stock/../tests/pos/tours/utils/product_screen_util";

const OIL = "زيت 1 لتر";
const SUGAR = "سكر 1 كيلو";
const DELIVERY = "توصيل";
const JUICE = "عصير 1 لتر";
const TUNA = "تونة";
const CHEESE = "جبنة رومي";
const OFFER = "عرض رمضان";
const DISCOUNT = "خصم";
const BELOW_COST = "أصناف سعرها أقل من التكلفة: ";
const RETURN_TOO_HIGH = "أصناف راجعة بسعر أعلى من سعر بيعها للعميل: ";
const REFUND_TOO_HIGH = "أصناف راجعة بأكثر مما دفعه العميل بعد خصم الإيصال: ";
const DISCOUNT_NOT_ALLOWED = "خصم يحتاج موافقة المدير: ";
const ORDER_NOT_CHECKED = "لا يوجد اتصال بالسيرفر، فلا يمكن التأكد من أسعار أمر البيع.";
const LIMIT_NOT_CHECKED = "لا يوجد اتصال بالسيرفر، فلا يمكن التأكد من حد ائتمان العميل.";

const add = (product) => ProductScreen.clickDisplayedProduct(product);
const press = (...keys) => ProductScreen.clickNumpad(...keys);
const typePrice = (price) => press("Price", ...price, "Qty");
const typeDiscount = (percent) => press("%", ...percent, "Qty");
// isOnline = false: يبحث في عملاء الشاشة فقط، دون أن يسأل السيرفر.
const chooseCustomer = (name, isOnline = true) => [
    ProductScreen.clickPartnerButton(),
    ProductScreen.clickCustomer(name, isOnline),
    ProductScreen.customerIsSelected(name),
];
// price: قيمة السطر كله، أي السعر × الكمية.
const lineIs = (productName, quantity, price) => Order.hasLine({ productName, quantity, price });
const pay = (method) => [
    ProductScreen.clickPayButton(),
    PaymentScreen.clickPaymentMethod(method),
    PaymentScreen.clickValidate(),
];
// أودو يلغي تحديد السطر عند الرجوع من شاشة الدفع.
const backToLine = (product, quantity) => [
    PaymentScreen.clickBackToProductScreen(),
    ProductScreen.clickLine(product, quantity),
];
const isSold = () => [FeedbackScreen.isShown(), FeedbackScreen.isContinueEnabled()];

const addVariant = (variant) => [
    add(JUICE),
    ProductConfigurator.pickRadio(variant),
    Dialog.confirm("Add"),
    Dialog.isNot(),
];
const variantIs = (attributeLine, price) =>
    Order.hasLine({ productName: JUICE, attributeLine, quantity: "1", price });
const addLot = (product, lot) => [add(product), Lots.enterLotNumber(lot, "lot"), Dialog.isNot()];
// شاشة المرتجع. lines: [الصنف، الكمية الراجعة].
const refund = (total, ...lines) => [
    ProductScreen.clickRefund(),
    TicketScreen.selectOrderByPrice(total),
    lines.map(([product, quantity]) => [
        {
            // الشاشة تختار أحد السطور بنفسها، والضغط على سطر مختار يزيد الكمية الراجعة.
            content: "اختيار " + product,
            trigger: `.ticket-screen .orderline:contains("${product}")`,
            run: ({ anchor }) => anchor.classList.contains("selected") || anchor.click(),
        },
        { trigger: `.ticket-screen .orderline.selected:contains("${product}")` },
        press(...quantity),
        TicketScreen.toRefundTextContains(quantity, product),
    ]),
    TicketScreen.confirmRefund(),
    PaymentScreen.isShown(),
    PaymentScreen.clickPaymentMethod("Cash"),
    PaymentScreen.clickValidate(),
];
// العرض: زيتان، ومعهما صنف يختاره العميل.
const addOffer = (choice) => [
    add(OFFER),
    Combo.clickQtyBtnAdd(OIL),
    Combo.select(choice),
    Dialog.confirm(),
    Dialog.isNot(),
];

// true: بلا رسالة أودو العامة عن انقطاع الاتصال، لأننا نختبر رسائلنا.
const disconnect = () => Offline.setOfflineMode(true);
const reconnect = () => [
    {
        // أودو يعلن انقطاع الاتصال للمتصفح بعد البيع بلحظة. لو أعدنا الاتصال قبلها يفشل الاختبار بلا سبب.
        content: "انتهى أودو من إعلان انقطاع الاتصال",
        trigger: "body",
        run: () => delay(300),
    },
    Offline.setOnlineMode(),
    // أودو يرسل بنفسه ما بيع بدون اتصال. ننتظر وصوله، ثم يراجعه الاختبار على السيرفر.
    {
        content: "وصلت الطلبات المدفوعة للسيرفر",
        trigger: "body",
        timeout: 30000,
        run: ({ waitUntil }) =>
            waitUntil(() => !posmodel.models["pos.order"].some((order) => order.isUnsyncedPaid), {
                timeout: 25000,
            }),
    },
];
// الكاشير يسأل العميل ثم يؤكد بيده أن المبلغ وصل. أودو لا يتأكد من البنك.
const customerPaysQr = (amount) => [
    PaymentScreen.qrPopupIsShown(amount),
    Dialog.confirm("Confirm"),
    PaymentScreen.qrPopupIsNotShown(),
];

// الكاشير: رسالة منع بلا زر للمتابعة، ويبقى الطلب كما هو.
const isRefused = (problem) => [
    Dialog.is({ title: "لا يمكن إتمام البيع", body: problem }),
    Dialog.confirm(),
    Dialog.isNot(),
];
// المدير: سؤال، والقرار له.
const managerAnswers = (button, buttonClass, ...problems) => [
    problems.map((body) => Dialog.is({ title: "موافقة المدير", body })),
    Dialog.proceed({ title: "موافقة المدير", button, buttonClass }),
    Dialog.isNot(),
];

function addTour(name, ...steps) {
    registry.category("web_tour.tours").add(name, {
        steps: () => [Chrome.startPoS(), steps, Chrome.endTour()].flat(Infinity),
    });
}

addTour(
    "wholesale_customer_price",
    add(OIL),
    lineIs(OIL, "1", "100.00"),
    chooseCustomer("عميل جملة"),
    lineIs(OIL, "1", "80.00"),
    // صنف يُضاف بعد اختيار العميل، ثم تتغير كميته.
    add(SUGAR),
    lineIs(SUGAR, "1", "40.00"),
    press("1", "2"),
    lineIs(SUGAR, "12", "480.00"),
    chooseCustomer("عميل نص جملة"),
    lineIs(OIL, "1", "90.00"),
    lineIs(SUGAR, "12", "540.00"),
    chooseCustomer("عميل قطاعي"),
    lineIs(OIL, "1", "100.00"),
    lineIs(SUGAR, "12", "600.00"),
    chooseCustomer("عميل جملة"),
    pay("Cash"),
    isSold()
);

addTour(
    "wholesale_typed_price",
    add(OIL),
    typePrice("85"),
    add(SUGAR),
    chooseCustomer("عميل جملة"),
    lineIs(SUGAR, "1", "40.00"),
    lineIs(OIL, "1", "85.00"),
    chooseCustomer("عميل نص جملة"),
    lineIs(SUGAR, "1", "45.00"),
    lineIs(OIL, "1", "85.00"),
    pay("Cash"),
    isSold()
);

addTour(
    "wholesale_cashier_below_cost",
    add(OIL),
    typePrice("60"),
    pay("Cash"),
    isRefused(BELOW_COST + OIL),
    // 75 بعد خصم 10% = 67.5
    backToLine(OIL),
    typePrice("75"),
    typeDiscount("10"),
    pay("Cash"),
    isRefused(BELOW_COST + OIL),
    // صحّح السعر، فيتم البيع بلا أي سؤال.
    backToLine(OIL),
    typeDiscount("0"),
    pay("Cash"),
    isSold()
);

addTour(
    "wholesale_manager_approval",
    // زيت بأقل من تكلفته، وسكر راجع بأكثر من سعره (50)، وتوصيل بالسالب.
    add(OIL),
    press("2"),
    typePrice("60"),
    add(SUGAR),
    typePrice("55"),
    press("+/-"),
    lineIs(SUGAR, "-1", "-55.00"),
    add(DELIVERY),
    press("+/-"),
    lineIs(DELIVERY, "-1", "-50.00"),
    pay("Cash"),
    managerAnswers(
        "رجوع",
        ".btn-secondary",
        BELOW_COST + OIL,
        RETURN_TOO_HIGH + SUGAR,
        DISCOUNT_NOT_ALLOWED + DELIVERY
    ),
    PaymentScreen.isShown(),
    PaymentScreen.clickValidate(),
    managerAnswers("متابعة البيع", ".btn-primary"),
    isSold(),
    // وله وحده أن يعدّل الدفع بعد التصديق.
    FeedbackScreen.clickEditPayment(),
    PaymentScreen.isShown()
);

addTour(
    "wholesale_cashier_edit_payment",
    add(OIL),
    pay("Cash"),
    isSold(),
    {
        content: "الكاشير لا يرى زر العودة إلى الدفع",
        trigger: ".feedback-screen:not(:has(.edit-order-payment))",
    },
    {
        content: "ولا يصل إليه بزر الرجوع في المتصفح",
        trigger: "body",
        run: () => window.history.back(),
    },
    ProductScreen.isShown()
);

addTour(
    "wholesale_cashier_credit_limit",
    chooseCustomer("عميل جملة"),
    add(OIL),
    press("5"),
    lineIs(OIL, "5", "400.00"),
    pay("Customer Account"),
    isSold(),
    FeedbackScreen.clickNextOrder(),
    chooseCustomer("عميل جملة"),
    add(OIL),
    press("2"),
    lineIs(OIL, "2", "160.00"),
    pay("Customer Account"),
    isRefused("حد الائتمان")
);

addTour(
    "wholesale_cashier_fast_payment",
    add(OIL),
    typePrice("60"),
    ProductScreen.clickFastPaymentButton("Cash"),
    isRefused(BELOW_COST + OIL),
    typePrice("75"),
    ProductScreen.clickFastPaymentButton("Cash"),
    isSold()
);

addTour(
    "wholesale_cashier_quotation_below_cost",
    PosSale.settleNthOrder(1),
    lineIs(OIL, "10", "600.00"),
    pay("Cash"),
    isRefused(BELOW_COST + OIL)
);

addTour(
    "wholesale_cashier_quotation_combo",
    // عرضان بـ 208، وتكلفتهما 200. أودو يحمّل كل صنف في سطر، ونصيب الزيت أقل من تكلفته (140).
    PosSale.settleNthOrder(1),
    lineIs(OFFER, "2", "0.00"),
    lineIs(OIL, "2", "138.66"),
    lineIs(SUGAR, "2", "69.34"),
    // نزّل الكاشير سعر السكر: المجموع 198.66، ثم 200.66.
    typePrice("30"),
    lineIs(SUGAR, "2", "60.00"),
    pay("Cash"),
    isRefused(BELOW_COST + OFFER),
    backToLine(SUGAR, "2"),
    typePrice("31"),
    pay("Cash"),
    isSold()
);

addTour(
    "wholesale_cashier_order_turned_into_a_return",
    PosSale.settleNthOrder(1),
    lineIs(DISCOUNT, "1", "-200.00"),
    ProductScreen.clickLine(OIL, "10"),
    press("+/-"),
    lineIs(OIL, "-10", "-1,000.00"),
    Order.hasTotal("-1,200.00"),
    pay("Cash"),
    isRefused(RETURN_TOO_HIGH + OIL),
    PaymentScreen.clickValidate(),
    isRefused(DISCOUNT_NOT_ALLOWED + DISCOUNT),
    // ثم حوّل سطر الخصم أيضًا.
    backToLine(DISCOUNT, "1"),
    press("+/-"),
    lineIs(DISCOUNT, "-1", "200.00"),
    Order.hasTotal("-800.00"),
    pay("Cash"),
    isSold()
);

// بضاعة راجعة يضيفها الكاشير بيده قبل أمر البيع. السعر المكتوب بيده يبقيها في سطر مستقل عن سطر الأمر.
const addReturned = (product, quantity, price, total) => [
    add(product),
    press(...quantity),
    typePrice(price),
    press("+/-"),
    lineIs(product, "-" + quantity, total),
];

addTour(
    "wholesale_cashier_return_beside_a_discounted_order",
    addReturned(OIL, "9", "100", "-900.00"),
    PosSale.settleNthOrder(1),
    lineIs(OIL, "10", "1,000.00"),
    lineIs(DISCOUNT, "1", "-200.00"),
    Order.hasTotal("-100.00"),
    pay("Cash"),
    isRefused(RETURN_TOO_HIGH + OIL),
    // سعر الزيت بعد خصم الأمر.
    backToLine(OIL, "-9"),
    typePrice("80"),
    lineIs(OIL, "-9", "-720.00"),
    Order.hasTotal("80.00"),
    pay("Cash"),
    isSold()
);

addTour(
    "wholesale_manager_return_beside_a_discounted_order",
    addReturned(OIL, "40", "90", "-3,600.00"),
    PosSale.settleNthOrder(1),
    lineIs(DISCOUNT, "1", "-1,000.00"),
    Order.hasTotal("400.00"),
    pay("Cash"),
    managerAnswers("متابعة البيع", ".btn-primary", RETURN_TOO_HIGH + OIL),
    isSold()
);

addTour(
    "wholesale_cashier_sale_beside_a_return_order",
    // السعر المكتوب بيده يبقي السطر مستقلًا عن سطر الأمر.
    add(OIL),
    press("1", "0", "0"),
    typePrice("70"),
    PosSale.settleNthOrder(1),
    lineIs(OIL, "100", "7,000.00"),
    lineIs(OIL, "-90", "-7,200.00"),
    Order.hasTotal("-200.00"),
    pay("Cash"),
    isRefused(RETURN_TOO_HIGH + OIL),
    // السعر العادي لعميل الجملة.
    backToLine(OIL, "100"),
    typePrice("80"),
    lineIs(OIL, "100", "8,000.00"),
    Order.hasTotal("800.00"),
    pay("Cash"),
    isSold()
);

addTour(
    "wholesale_manager_combo_beside_a_return_order",
    addOffer(SUGAR),
    lineIs(OFFER, "1", "216.00"),
    PosSale.settleNthOrder(1),
    lineIs(OIL, "-3", "-300.00"),
    Order.hasTotal("-84.00"),
    pay("Cash"),
    managerAnswers("متابعة البيع", ".btn-primary", RETURN_TOO_HIGH + OIL),
    isSold()
);

addTour(
    "wholesale_cashier_deposit_over_limit",
    PosSale.downPaymentFirstOrder("+10"),
    pay("Cash"),
    isRefused("حد الائتمان")
);

addTour(
    "wholesale_cashier_refund_old_receipt",
    ProductScreen.clickRefund(),
    TicketScreen.selectOrderByPrice("200.00"),
    press("1"),
    TicketScreen.toRefundTextContains("1"),
    TicketScreen.confirmRefund(),
    PaymentScreen.isShown(),
    PaymentScreen.clickBackToProductScreen(),
    ProductScreen.customerIsSelected("عميل قطاعي"),
    // الشاشة تكتب السالب في الكمية والإجمالي، لا في قيمة السطر.
    lineIs(OIL, "-1", "100.00"),
    Order.hasTotal("-100.00"),
    pay("Cash"),
    isSold()
);

addTour(
    "wholesale_cashier_refund_discounted_receipt",
    refund("850.00", [OIL, "10"]),
    isRefused(REFUND_TOO_HIGH + OIL),
    // أودو لا يسمح بتعديل طلب المرتجع، فيحذفه الكاشير ويبدأ من جديد.
    PaymentScreen.clickBackToProductScreen(),
    Chrome.clickOrders(),
    TicketScreen.deleteOrder("-1,000.00"),
    Dialog.confirm(),
    Dialog.isNot(),
    Chrome.clickRegister(),
    refund("850.00", [OIL, "10"], [DISCOUNT, "1"]),
    isSold()
);

addTour(
    "wholesale_cashier_refund_in_parts",
    refund("850.00", [SUGAR, "1"]),
    isSold(),
    FeedbackScreen.clickNextOrder(),
    refund("850.00", [OIL, "3"], [DISCOUNT, "0.3"]),
    isSold(),
    FeedbackScreen.clickNextOrder(),
    refund("850.00", [OIL, "2"], [DISCOUNT, "0.7"]),
    isSold(),
    FeedbackScreen.clickNextOrder(),
    refund("850.00", [OIL, "5"]),
    isSold()
);

addTour(
    "wholesale_manager_refund_discounted_receipt",
    refund("108.00", [OFFER, "1"]),
    managerAnswers("متابعة البيع", ".btn-primary", REFUND_TOO_HIGH + OFFER),
    isSold()
);

addTour(
    "wholesale_variant_price",
    addVariant("جوافة"),
    variantIs("جوافة", "100.00"),
    chooseCustomer("عميل جملة"),
    variantIs("جوافة", "80.00"),
    addVariant("مانجو"),
    variantIs("مانجو", "80.00"),
    // تكلفة المانجو وحدها أعلى من سعر الجملة.
    pay("Cash"),
    isRefused(BELOW_COST + JUICE + " (مانجو)"),
    PaymentScreen.clickBackToProductScreen(),
    chooseCustomer("عميل نص جملة"),
    variantIs("جوافة", "90.00"),
    variantIs("مانجو", "90.00"),
    pay("Cash"),
    isSold()
);

addTour(
    "wholesale_lot_price",
    addLot(TUNA, "T1"),
    press("2"),
    lineIs(TUNA, "2", "200.00"),
    chooseCustomer("عميل جملة"),
    lineIs(TUNA, "2", "160.00"),
    // كل تشغيلة في سطر، والسعر يتغير في السطرين معًا.
    addLot(TUNA, "T2"),
    lineIs(TUNA, "1", "80.00"),
    chooseCustomer("عميل نص جملة"),
    lineIs(TUNA, "2", "180.00"),
    lineIs(TUNA, "1", "90.00"),
    // 90 بعد خصم 30% = 63
    typeDiscount("30"),
    pay("Cash"),
    isRefused(BELOW_COST + TUNA),
    backToLine(TUNA),
    typeDiscount("0"),
    pay("Cash"),
    isSold()
);

addTour(
    "wholesale_weight_price",
    add(CHEESE),
    press("1", ".", "5"),
    lineIs(CHEESE, "1.5", "150.00"),
    chooseCustomer("عميل جملة"),
    lineIs(CHEESE, "1.5", "120.00"),
    chooseCustomer("عميل نص جملة"),
    lineIs(CHEESE, "1.5", "135.00"),
    typeDiscount("30"),
    pay("Cash"),
    isRefused(BELOW_COST + CHEESE),
    backToLine(CHEESE),
    typeDiscount("0"),
    pay("Cash"),
    isSold()
);

addTour(
    "wholesale_cashier_combo",
    // العرض بـ 216. مع الجبنة الغالية تكلفته 290.
    addOffer(CHEESE),
    lineIs(OFFER, "1", "216.00"),
    pay("Cash"),
    isRefused(BELOW_COST + OFFER),
    backToLine(OFFER),
    press("⌫", "⌫"),
    Order.doesNotHaveLine(),
    // مع السكر تكلفته 164.16: خصم 25% خسارة، وخصم 24% بالتكلفة بالضبط مع أن الزيت وحده بخسارة.
    // وكل صنف سعره مقرَّب وحده، فمجموعها 164.15: قرش لا يمنع البيع.
    addOffer(SUGAR),
    press("2"),
    typeDiscount("25"),
    lineIs(OFFER, "2", "324.00"),
    pay("Cash"),
    isRefused(BELOW_COST + OFFER),
    backToLine(OFFER, "2"),
    typeDiscount("24"),
    pay("Cash"),
    isSold(),
    FeedbackScreen.clickNextOrder(),
    // عرض راجع بلا إيصال، وعميل الجملة يشتري أصنافه وحدها بـ 200.
    chooseCustomer("عميل جملة"),
    addOffer(SUGAR),
    press("+/-"),
    lineIs(OFFER, "-1", "-216.00"),
    pay("Cash"),
    isRefused(RETURN_TOO_HIGH + OFFER),
    backToLine(OFFER, "-1"),
    // فك العرض: كل صنف يصبح سطرًا عاديًا بسعر العميل.
    ProductScreen.clickControlButtonMore(),
    ProductScreen.clickBreakCombo(),
    Order.doesNotHaveLine({ productName: OFFER }),
    lineIs(OIL, "-2", "-160.00"),
    lineIs(SUGAR, "-1", "-40.00"),
    pay("Cash"),
    isSold()
);

addTour(
    "wholesale_manager_combo",
    // عرض راجع بـ 216، وفي الطلب نفسه عرضان بخصم 10%، أي أن الزيت بيع بـ 77.76.
    addOffer(SUGAR),
    press("+/-"),
    lineIs(OFFER, "-1", "-216.00"),
    addOffer(CHEESE),
    press("2"),
    typeDiscount("10"),
    lineIs(OFFER, "2", "388.80"),
    pay("Cash"),
    managerAnswers(
        "متابعة البيع",
        ".btn-primary",
        BELOW_COST + OFFER,
        RETURN_TOO_HIGH + OFFER
    ),
    isSold()
);

addTour(
    "wholesale_cashier_offline",
    // أمر بيع مؤكد بسعره العادي: لا يمنعه إلا انقطاع الاتصال، ويتم بمجرد عودته.
    PosSale.settleNthOrder(1),
    lineIs(OIL, "10", "800.00"),
    disconnect(),
    pay("Cash"),
    isRefused(ORDER_NOT_CHECKED),
    reconnect(),
    PaymentScreen.clickValidate(),
    isSold(),
    FeedbackScreen.clickNextOrder(),
    // طلب جديد كله بدون اتصال: الآجل يُمنع، والنقدي يتم.
    disconnect(),
    chooseCustomer("عميل جملة", false),
    add(OIL),
    lineIs(OIL, "1", "80.00"),
    pay("Customer Account"),
    isRefused(LIMIT_NOT_CHECKED),
    PaymentScreen.clickPaymentlineDelButton("Customer Account", "80.00"),
    PaymentScreen.clickPaymentMethod("Cash"),
    PaymentScreen.clickValidate(),
    isSold(),
    reconnect()
);

addTour(
    "wholesale_manager_offline",
    PosSale.settleNthOrder(1),
    lineIs(OIL, "10", "800.00"),
    disconnect(),
    pay("Customer Account"),
    managerAnswers("رجوع", ".btn-secondary", ORDER_NOT_CHECKED, LIMIT_NOT_CHECKED),
    PaymentScreen.isShown(),
    PaymentScreen.clickValidate(),
    managerAnswers("متابعة البيع", ".btn-primary"),
    isSold(),
    reconnect()
);

addTour(
    "wholesale_cashier_qr_payment",
    add(OIL),
    typePrice("60"),
    ProductScreen.clickFastPaymentButton("QR"),
    customerPaysQr("60.00"),
    isRefused(BELOW_COST + OIL),
    // العميل دفع فعلًا، فدفعته باقية. يصحح الكاشير السعر ويأخذ الفرق فقط.
    typePrice("75"),
    pay("Cash"),
    isSold(),
    FeedbackScreen.clickNextOrder(),
    // ومن شاشة الدفع يصدّق أودو الطلب وحده بعد QR، فتمنعه القاعدة نفسها.
    add(OIL),
    typePrice("60"),
    ProductScreen.clickPayButton(),
    PaymentScreen.clickPaymentMethod("QR"),
    customerPaysQr("60.00"),
    isRefused(BELOW_COST + OIL),
    PaymentScreen.isShown()
);
