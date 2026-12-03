import streamlit as st

st.set_page_config(
    page_title="SmartRoster",
    page_icon="📅",
    layout="wide"
)

st.title("Smart Roster Management System")

st.subheader("DATASTRAW Internship Assessment")

st.success("Application environment is working!")

st.write("Welcome to SmartRoster.")

col1, col2, col3 = st.columns(3)

with col1:
    st.metric("Employees", 30)

with col2:
    st.metric("Brands", 25)

with col3:
    st.metric("Operational Pods", 5)