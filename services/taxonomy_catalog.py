"""The proposed closed taxonomy for AI enrichment (10 groups, 29 topics, two special labels).

STATUS: FROZEN (technical approval of the owner for the demo, 2026-11-18; not an independent BU review). `FROZEN_SHA256` is the
hash of this exact content (see `is_frozen`). Any later change to a topic, rule or definition changes the hash, so the
catalogue cannot drift unnoticed: `is_frozen()` turns False and real (paid) calls are refused. A real change means a new
version (`VERSION`), a new freeze, and re-enrichment of the issues analysed with the old one.

Design decisions (owner, 2026-11-18): the main topic is the system or object that has the defect; medical context
(`medical_context`) and activity (`activity_stage`) are metadata, not groups; furniture reuses KT-03 and layout is the
single new topic KT-05; structure and outdoor works are separate topics (NT-03, NT-04) because they differ in
technical nature. Codes look like `KT-01` so they can never be mistaken for the A–T column letters. Column G is not
an input and is never changed.
"""
from services.taxonomy import Taxonomy, Topic

VERSION = "taxonomy-v1"
FROZEN_SHA256: str | None = "f63e7939534dc22f0c0fa42a445612f35259ddbddd996c0315378e3aa296e9b3"   # frozen 2026-11-18 13:58 +0700: the owner approved this catalogue (technical approval for the demo, not a BU review)

GROUPS = {
    "KT": "Kiến trúc, nội thất & hoàn thiện",
    "CUA": "Cửa, khóa & phụ kiện",
    "DIEN": "Điện & chiếu sáng",
    "CTN": "Cấp thoát nước & điều hòa thông gió",
    "PCCC": "PCCC & thoát hiểm",
    "DN": "Điện nhẹ & giám sát",
    "NT": "Ngoại thất, kết cấu & chống thấm",
    "BT": "Tiếp cận & bảo trì",
    "NHAN": "Nhãn & hồ sơ",
    "TM": "Thang máy & thiết bị vận chuyển",
}

# code, label, definition, applies_when, not_when
_TOPICS = (
    ("KT-01", "Sàn, ốp lát & nền", "Hiện trạng sàn, ốp lát và nền.",
     "Lỗi ở bề mặt sàn, ốp lát, nền: chênh cao, khe tiếp giáp, ố, bong, nứt, cháy sàn.",
     "Trần, tường, vách (KT-02); thoát nước sàn hoặc đọng nước trong nhà (CTN-02); chống thấm sàn (NT-01)."),
    ("KT-02", "Trần, tường, vách & kính", "Hiện trạng trần, tường, vách và kính, kể cả kính mặt ngoài.",
     "Khe hở, nứt, cong vênh, bám bẩn, thiếu vách hoặc kính ở chính bề mặt đó.",
     "Sàn, ốp lát (KT-01); cửa kính (CUA-01); thấm hoặc hắt nước qua tường, kính (NT-01); cửa thăm trên trần (BT-01)."),
    ("KT-03", "Nội thất, quầy & trang trí", "Đồ nội thất, quầy cố định, chi tiết trang trí và thẩm mỹ, kể cả sai khác so với concept nội thất.",
     "Lỗi nằm ở chính đồ vật hoặc chi tiết trang trí: kích thước, chất lượng, vị trí, bị che khuất, không đạt thẩm mỹ.",
     "Vấn đề là cách tổ chức không gian (KT-05); tài liệu, bản vẽ (NHAN-02)."),
    ("KT-04", "Lan can, tay vịn, bậc & lối đi", "Lan can, tay vịn, bậc, gờ chống ngã, độ rộng và an toàn của lối đi trong nhà.",
     "Lỗi an toàn hoặc độ rộng lối đi, lan can, tay vịn, bậc thang.",
     "Biển, lối, thang thoát hiểm theo nghĩa PCCC (PCCC-02); độ dốc ngoài trời gây đọng nước (NT-02)."),
    ("KT-05", "Bố trí công năng & không gian", "Tổ chức không gian và công năng của khu vực.",
     "Nguồn nêu vấn đề về công năng hoặc không gian: thiếu hoặc thừa phòng hay ngăn cách, vị trí của một chức năng không phù hợp, vách và cửa ngăn, dòng di chuyển hoặc ùn tắc.",
     "Lỗi của một đồ vật cụ thể (KT-03); cửa hỏng (CUA-01); không gian thao tác hay lối vào để bảo trì (BT-01); một vật thể chỉ nằm gần vật thể khác mà nguồn không nêu vấn đề công năng hay không gian (chọn chủ đề của vật thể đó, ví dụ DIEN-04 cho ổ cắm, KT-03 cho đồ vật)."),
    ("CUA-01", "Cửa đi, cửa chống cháy & cửa thoát hiểm", "Cửa đi và cổng các loại, kể cả cửa chống cháy và cửa thoát hiểm.",
     "Mọi vấn đề của chính cánh cửa: đóng/mở, bản lề, khe hở, thiếu cửa, kể cả cửa chống cháy và thoát hiểm. Là cửa chống cháy hay thoát hiểm không tự thêm chủ đề phụ PCCC; chỉ thêm khi nguồn nêu một vấn đề PCCC độc lập.",
     "Khóa cơ, tay nắm (CUA-03); cửa tự động (CUA-02); cửa thăm (BT-01); access control (DN-02). PCCC-01 hoặc PCCC-02 chỉ là chủ đề phụ khi nguồn nêu riêng vấn đề báo cháy, tăng áp, biển hoặc lối thoát hiểm."),
    ("CUA-02", "Cửa tự động", "Cửa tự động kính, cảm biến, cửa trượt.",
     "Cửa tự động đóng mở không ổn định hoặc hỏng.", "Cửa thường (CUA-01); access control (DN-02)."),
    ("CUA-03", "Khóa cơ, tay nắm & phụ kiện", "Khóa cơ, chìa, master key, tay nắm và phụ kiện cửa.",
     "Loại khóa, số lượng chìa, tay nắm, phụ kiện cửa.", "Khóa điện tử, access, FaceID (DN-02)."),
    ("DIEN-01", "Tủ điện, CB, nguồn & UPS", "Tủ điện, CB, nguồn cấp, UPS, máy phát, kể cả cho thiết bị y tế.",
     "Tủ điện, CB, thiếu nguồn tại vị trí thiết bị, UPS, máy phát, vị trí hoặc tiêu chuẩn tủ điện.",
     "Đèn (DIEN-02, DIEN-03); ổ cắm, đường đi dây (DIEN-04); nước RO, cấp nước cho thiết bị (CTN-01); nhãn trên tủ hoặc CB (NHAN-01)."),
    ("DIEN-02", "Chiếu sáng", "Chiếu sáng thông thường: mạch đèn, độ rọi, đèn cảnh quan.",
     "Mạch đèn, nhóm điều khiển đèn, độ rọi, đèn cảnh quan.",
     "Đèn sự cố, đèn thoát nạn (DIEN-03); lỗi hiển thị trên BMS (DN-01)."),
    ("DIEN-03", "Đèn sự cố & đèn chỉ dẫn thoát nạn", "Thiết bị chiếu sáng sự cố và đèn hoặc biển exit có nguồn sáng.",
     "Đèn sự cố; đèn hoặc biển exit có nguồn sáng không sáng, bị che khuất.",
     "Biển chỉ dẫn thoát hiểm không phát sáng, lối, thang thoát hiểm (PCCC-02); đèn tín hiệu, chuông, còi của hệ thống báo cháy (PCCC-01); nhãn, tem (NHAN-01)."),
    ("DIEN-04", "Ổ cắm, ống luồn dây, máng & khay cáp", "Ổ cắm, ống luồn dây, máng, khay cáp và đường đi dây điện.",
     "Ổ cắm, ống luồn, máng, khay cáp, khoét lỗ đi dây, cố định dây.", "Cáp tín hiệu mạng (DN-03); đường ống nước (CTN-01)."),
    ("CTN-01", "Cấp nước, ống, van & áp lực", "Cấp nước, đường ống, van, áp lực, nước RO, bể, bơm, phao, kể cả cho thiết bị y tế.",
     "Thiếu đường cấp, áp lực, van, bơm, phao, bể, nước RO.", "Thoát nước, nước thải (CTN-02); điện hoặc CB cho thiết bị (DIEN-01); nhãn trên van (NHAN-01)."),
    ("CTN-02", "Thoát nước, nước thải & nước ngưng", "Thoát nước trong nhà, nước thải, nước ngưng.",
     "Thoát sàn, nước thải và hệ thống xử lý, nước ngưng, bảo ôn ống nước ngưng, đọng nước trong nhà.",
     "Nước mưa và đọng nước ngoài trời (NT-02)."),
    ("CTN-03", "Điều hòa & thông gió", "Điều hòa, thông gió, chiller, AHU/FCU/PAU, quạt, cửa gió.",
     "Điều hòa, chiller, quạt, cửa gió, cân chỉnh lưu lượng gió, cấp khí bù.", "Hút khói, tăng áp thuộc PCCC (PCCC-01)."),
    ("PCCC-01", "Báo cháy & thiết bị PCCC", "Hệ thống phòng cháy chữa cháy.",
     "Thiết bị và hệ thống báo cháy (đầu báo, trung tâm, chuông, còi, đèn tín hiệu của đầu báo, nút nhấn khẩn), chữa cháy, bơm chữa cháy, tăng áp cầu thang, hút khói, cấu hình hoặc đặt tên trên hệ thống báo cháy.",
     "Cửa chống cháy (CUA-01); biển, lối thoát hiểm (PCCC-02); đèn sự cố hoặc đèn exit (DIEN-03); nhãn, tem hay biển vị trí trên thiết bị PCCC (NHAN-01); giấy kiểm định (NHAN-02)."),
    ("PCCC-02", "Biển, lối & thang thoát hiểm", "Biển chỉ dẫn, lối đi và cầu thang thoát hiểm.",
     "Biển chỉ dẫn thoát hiểm không phát sáng (dán, treo), lối thoát và cầu thang thoát hiểm: thiếu biển, biển sai hướng, lối bị chặn.",
     "Cửa (CUA-01); đèn hoặc biển exit có nguồn sáng (DIEN-03); biển thông tin chung, biển nội quy hay biển vị trí bình chữa cháy (NHAN-01); đèn tín hiệu báo cháy (PCCC-01)."),
    ("DN-01", "Giám sát, BMS & cảm biến", "Lớp giám sát và điều khiển: BMS, SCADA, cảm biến, đồ họa.",
     "Lỗi nằm ở hiển thị, đồ họa, cảnh báo, cảm biến hoặc logic điều khiển.",
     "Lỗi của chính hệ thống bị giám sát (ví dụ DIEN-01, CTN-01, CTN-03): chọn hệ thống đó làm chủ đề chính."),
    ("DN-02", "An ninh (camera, kiểm soát ra vào)", "Camera, access control, FaceID, kiểm soát bãi xe.",
     "Camera, kiểm soát ra vào, FaceID, hệ thống kiểm soát bãi xe.", "Khóa cơ (CUA-03); cánh cửa (CUA-01)."),
    ("DN-03", "Mạng & cáp tín hiệu", "Mạng, đầu chờ mạng, tủ mạng, cáp tín hiệu.",
     "Mạng, wifi, đầu chờ mạng, tủ mạng, cáp tín hiệu và nhãn đầu nối cáp tín hiệu.", "Cáp điện (DIEN-04); nhãn chung (NHAN-01)."),
    ("DN-04", "Âm thanh, gọi & thông báo", "Âm thanh công cộng, loa, micro, gọi y tá hoặc quầy, thông báo.",
     "Loa, micro, âm thanh công cộng, hệ thống gọi, thông báo.", "Thang máy và bộ gọi thang máy (TM-01)."),
    ("NT-01", "Chống thấm, mái & hắt nước", "Chống thấm, mái, mái kính, hắt nước, thấm ngấm.",
     "Thấm, dột, hắt nước, lớp chống thấm, mái và mái kính về mặt thấm nước.",
     "Khung hoặc kết cấu mái (NT-03); đọng nước do độ dốc (NT-02, CTN-02)."),
    ("NT-02", "Thoát nước mưa, hố ga & độ dốc", "Thoát nước mưa ngoài trời, hố ga, mương, độ dốc.",
     "Miệng thu nước mưa, hố ga, mương, độ dốc gây đọng nước ngoài trời.", "Thoát nước trong nhà (CTN-02)."),
    ("NT-03", "Kết cấu & mái che", "Kết cấu chịu lực và mái che.",
     "Kết cấu thép hoặc bê tông, khung, giằng, đai ốc, nhà xe hoặc mái che về mặt kết cấu và an toàn kết cấu.",
     "Thấm, dột (NT-01); hoàn thiện bề mặt (KT-01, KT-02); đường, bó vỉa, cảnh quan (NT-04)."),
    ("NT-04", "Hạ tầng ngoài nhà & cảnh quan", "Các hạng mục hạ tầng và cảnh quan ngoài nhà.",
     "Đường nội bộ, bó vỉa, vạch kẻ đường, hàng rào, sân, phần xây dựng của bãi xe, cảnh quan, cây xanh.",
     "Thoát nước mưa (NT-02); kết cấu (NT-03); kiểm soát bãi xe (DN-02); đèn cảnh quan (DIEN-02)."),
    ("BT-01", "Cửa thăm, lối vào trần & không gian thao tác", "Khả năng tiếp cận để bảo trì: cửa thăm, lỗ thăm, lối vào trần, không gian thao tác.",
     "Thiếu hoặc không đủ cửa thăm, lỗ thăm, lối vào trần hoặc thiết bị, không đủ không gian thao tác bảo trì.", "Cửa đi (CUA-01)."),
    ("NHAN-01", "Nhãn, ký hiệu, tem & biển chỉ dẫn", "Nhãn, ký hiệu, tem nhận diện và biển chỉ dẫn thông tin.",
     "Thiếu hoặc sai nhãn, tem, ký hiệu trên van, CB, cáp, thiết bị; biển thông tin, biển nội quy PCCC, biển vị trí bình hoặc hộp chữa cháy.",
     "Biển chỉ dẫn thoát hiểm (PCCC-02); đèn hoặc biển exit có nguồn sáng (DIEN-03); tài liệu, giấy kiểm định (NHAN-02); chức năng của van, CB, cáp hoặc thiết bị báo cháy hỏng hay thiếu (CTN-01, DIEN-01, DN-03, PCCC-01): chỉ khi lỗi là nhãn mới chọn chủ đề này."),
    ("NHAN-02", "Hồ sơ, bản vẽ & tài liệu bàn giao", "Tài liệu: bản vẽ, hồ sơ và tài liệu bàn giao.",
     "Đối tượng là tài liệu: bản vẽ hoàn công, hồ sơ, chứng nhận kiểm định, giải trình, hướng dẫn vận hành.",
     "Vật thể lắp khác thiết kế (ví dụ CUA-01, KT-03): phân loại theo vật thể, không vào đây."),
    ("TM-01", "Thang máy & thiết bị vận chuyển", "Thang máy và thiết bị vận chuyển.",
     "Thang máy, thang cuốn, thiết bị nâng: cơ khí, điều khiển, bộ gọi, báo động.", "Loa và âm thanh chung (DN-04)."),
)

RULES = (
    "R1. Phân loại dựa trên D (vị trí), E (mô tả) và H (phương án) cùng nhau; D thường nêu hệ thống khi E chỉ là trạng thái.",
    "R2. Chủ đề chính là hệ thống hoặc đối tượng phát sinh lỗi. Bối cảnh y tế, giai đoạn/hoạt động và kiểu sai khác (sai concept, sai bản vẽ) không phải chủ đề chính.",
    "R3. Bối cảnh y tế là metadata: tủ điện trong khu y tế là DIEN-01, nước RO cho máy hấp là CTN-01, lối vào trần phòng mổ là BT-01.",
    "R4. Vận hành thử, vệ sinh là metadata giai đoạn: hệ thống đang chạy thử vẫn phân loại theo hệ thống; kính cần vệ sinh là KT-02.",
    "R5. Cửa luôn là CUA-01, kể cả cửa chống cháy hay thoát hiểm. Chủ đề phụ PCCC-01 hoặc PCCC-02 CHỈ khi nguồn nêu thêm một vấn đề PCCC độc lập (báo cháy, tăng áp, hút khói, biển hoặc lối thoát hiểm); việc cửa là cửa chống cháy hoặc thoát hiểm không đủ để thêm chủ đề phụ.",
    "R6. Đèn thường là DIEN-02; đèn sự cố và đèn hoặc biển exit có nguồn sáng là DIEN-03. Biển thoát hiểm không phát sáng, lối và thang thoát hiểm là PCCC-02. Hệ thống báo cháy (đầu báo, trung tâm, chuông, còi, đèn tín hiệu của đầu báo), tăng áp, hút khói, chữa cháy là PCCC-01. Nhãn, tem, biển thông tin, biển nội quy PCCC và biển vị trí thiết bị chữa cháy là NHAN-01 khi lỗi chính là nhãn hay biển đó. Ví dụ minh họa (tự soạn): 'đèn exit không sáng' là DIEN-03; 'chưa lắp biển chỉ hướng thoát hiểm tại ngã rẽ' là PCCC-02; 'đầu báo khói hỏng đèn tín hiệu' là PCCC-01; 'nhãn trên tủ báo cháy bị mờ' là NHAN-01.",
    "R7. DN-01 chỉ khi lỗi ở hiển thị, điều khiển hoặc cảm biến; nếu hệ thống bị giám sát hỏng thì chọn hệ thống đó, DN-01 làm phụ.",
    "R8. KT-03 khi đối tượng là đồ vật, quầy, trang trí. KT-05 CHỈ khi nguồn nêu vấn đề công năng hoặc không gian (ùn tắc, thiếu chỗ, vị trí chức năng không phù hợp, vách hay cửa ngăn); một vật thể nằm gần vật thể khác mà nguồn không nêu vấn đề đó thì phân loại theo vật thể. Đồ vật quá lớn gây thiếu lối đi: chính KT-03, phụ KT-05.",
    "R9. Khóa cơ và chìa là CUA-03; khóa điện tử, access, FaceID là DN-02.",
    "R10. Đọng nước: NT-02 (ngoài trời) hoặc CTN-02 (trong nhà); thấm hoặc hắt nước qua mái, tường: NT-01.",
    "R11. NHAN-02 chỉ khi đối tượng là tài liệu; vật thể lắp khác thiết kế được phân loại theo vật thể.",
    "R12. Ngoài trời: thấm, dột là NT-01; nước mưa là NT-02; khung và kết cấu chịu lực là NT-03; đường, bó vỉa, vạch kẻ, sân, cảnh quan là NT-04.",
    "R13. Nhiều vấn đề trong một ô: chủ đề chính là vấn đề nêu đầu; tối đa hai chủ đề phụ.",
    "R14. KHAC khi rõ nội dung nhưng không có chủ đề phù hợp (kèm gợi ý tên, không phải danh mục); CXD khi văn bản hỏng, bị cắt hoặc chỉ là trạng thái mà cột D cũng không cho biết hệ thống. Với CXD vẫn có thể điền metadata nếu có căn cứ.",
)

STAGES = {
    "commissioning": "Vận hành thử, chạy thử, test, hiệu chỉnh, căn chỉnh",
    "cleaning": "Vệ sinh bàn giao, nghiệm thu vệ sinh",
}
MEDICAL_NOTE = ("medical_context chỉ là 'yes' khi D, E hoặc H nêu rõ thiết bị hoặc khu y tế (phải trích nguyên văn), hoặc khi cột D bắt đầu bằng "
                "'TBYT'. Không nêu thì để trống; trống không có nghĩa là không phải y tế.")


def build() -> Taxonomy:
    topics = {code: Topic(code, code.split("-")[0], label, definition, False, applies, not_)
              for code, label, definition, applies, not_ in _TOPICS}
    return Taxonomy(VERSION, GROUPS, topics, "KHAC", "CXD", STAGES, RULES, MEDICAL_NOTE)


TAXONOMY = build()


def catalog_sha256() -> str:
    return TAXONOMY.sha256()


def is_frozen() -> bool:
    """True only after the owner confirmed the catalogue and wrote its hash into FROZEN_SHA256."""
    return FROZEN_SHA256 is not None and FROZEN_SHA256 == catalog_sha256()
