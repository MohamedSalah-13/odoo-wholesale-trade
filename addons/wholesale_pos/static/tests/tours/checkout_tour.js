// خطوات الكاشير في الشاشة. يشغّلها tests/test_checkout_screen.py في متصفح حقيقي، ثم يراجع ما وصل للسيرفر.
// نستخدم خطوات أودو الجاهزة (ProductScreen وغيرها)، فلو غيّر أودو شكل الشاشة غيّرها معه.
// الأسعار من tests/common.py. الزيت: التكلفة 70، القطاعي 100، نص الجملة 90، الجملة 80.

import { registry } from "@web/core/registry";
import * as Dialog from "@point_of_sale/../tests/generic_helpers/dialog_util";
import * as Order from "@point_of_sale/../tests/generic_helpers/order_widget_util";
import * as Chrome from "@point_of_sale/../tests/pos/tours/utils/chrome_util";
import * as FeedbackScreen from "@point_of_sale/../tests/pos/tours/utils/feedback_screen_util";
import * as PaymentScreen from "@point_of_sale/../tests/pos/tours/utils/payment_screen_util";
import * as ProductScreen from "@point_of_sale/../tests/pos/tours/utils/product_screen_util";
import * as PosSale from "@pos_sale/../tests/tours/utils/pos_sale_utils";

const OIL = "زيت 1 لتر";
const SUGAR = "سكر 1 كيلو";
const DELIVERY = "توصيل";
const BELOW_COST = "أصناف سعرها أقل من التكلفة: ";

const add = (product) => ProductScreen.clickDisplayedProduct(product);
const press = (...keys) => ProductScreen.clickNumpad(...keys);
const typePrice = (price) => press("Price", ...price, "Qty");
const typeDiscount = (percent) => press("%", ...percent, "Qty");
const chooseCustomer = (name) => [
    ProductScreen.clickPartnerButton(),
    ProductScreen.clickCustomer(name),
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
const backToLine = (product) => [
    PaymentScreen.clickBackToProductScreen(),
    ProductScreen.clickLine(product),
];
const isSold = () => [FeedbackScreen.isShown(), FeedbackScreen.isContinueEnabled()];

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
        "أصناف راجعة بسعر أعلى من سعر بيعها للعميل: " + SUGAR,
        "خصم يحتاج موافقة المدير: " + DELIVERY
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
    "wholesale_cashier_deposit_over_limit",
    PosSale.downPaymentFirstOrder("+10"),
    pay("Cash"),
    isRefused("حد الائتمان")
);
