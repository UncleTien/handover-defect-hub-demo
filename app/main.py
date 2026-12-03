from pathlib import Path

import streamlit as st

from app.overview import render_overview


st.set_page_config(page_title="HANDOVER · Nghiệm thu bàn giao", layout="wide",
                   menu_items={"Get Help": None, "Report a bug": None})
styles = Path(__file__).with_name("styles.css").read_text(encoding="utf-8")
st.html(f"<style>{styles}</style>")

st.sidebar.html(
    '<div class="handover-brand"><span class="handover-brand-mark">B</span>'
    '<div><strong>HANDOVER</strong><small>Nghiệm thu bàn giao</small></div></div>'
)
navigation = st.navigation({
    "": [st.Page(render_overview, title="Tổng quan", icon=":material/space_dashboard:",
                    default=True)],
    "Quy trình nghiệm thu": [
        st.Page("views/1_Upload.py", title="Tải PDF", icon=":material/upload_file:", url_path="upload"),
        st.Page("views/2_Review.py", title="Duyệt dữ liệu", icon=":material/fact_check:", url_path="review"),
        st.Page("views/3_Dashboard.py", title="Báo cáo", icon=":material/bar_chart:", url_path="dashboard"),
    ],
    "Theo dõi": [
        st.Page("views/4_Data_Management.py", title="Quản lý lượt tải",
                icon=":material/folder_open:", url_path="batches"),
        st.Page("views/5_Analytics.py", title="Phân tích dữ liệu",
                icon=":material/insights:", url_path="analytics"),
    ],
})
navigation.run()
