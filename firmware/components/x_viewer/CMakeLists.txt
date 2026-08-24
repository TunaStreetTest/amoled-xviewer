idf_component_register(
    SRCS        "src/x_viewer_app.cpp"
                "src/x_viewer_client.cpp"
    INCLUDE_DIRS "include"
    REQUIRES    esp_http_client esp_lcd nvs_flash json
    PRIV_REQUIRES esp_timer
)
