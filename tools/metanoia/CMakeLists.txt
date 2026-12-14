# Include from the dsp56300 top-level project after add_subdirectory(source).
add_executable(metaTrace trace.cpp)
target_link_libraries(metaTrace PRIVATE dsp56kEmu)
add_executable(metaFcs fcs.cpp)
target_link_libraries(metaFcs PRIVATE dsp56kEmu)
add_executable(metaHandshake handshake.cpp)
target_link_libraries(metaHandshake PRIVATE dsp56kEmu)

# Embed the source so the runner can assemble the image-specific CRC calls.
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/ptm.asm")
file(READ "${CMAKE_CURRENT_SOURCE_DIR}/ptm.asm" PTM_SOURCE)
configure_file(ptm_source.h.in ptm_source.h @ONLY)
target_include_directories(metaHandshake PRIVATE "${CMAKE_CURRENT_BINARY_DIR}")

# Optional Verilator 5 co-simulation. Use the same interpreter and line clock.
set(META_VERILATOR_ROOT "" CACHE PATH "Verilator installation with bin/ and include/")
if(META_VERILATOR_ROOT)
    set(rtl_dir "${CMAKE_CURRENT_BINARY_DIR}/ptm_rtl")
    set(rtl_src "${CMAKE_CURRENT_SOURCE_DIR}/ptm_device.sv")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${rtl_src}")
    execute_process(COMMAND "${CMAKE_COMMAND}" -E env "VERILATOR_ROOT=${META_VERILATOR_ROOT}"
        "${META_VERILATOR_ROOT}/bin/verilator" --cc --Mdir "${rtl_dir}" "${rtl_src}"
        RESULT_VARIABLE result)
    if(NOT result EQUAL 0)
        message(FATAL_ERROR "PTM Verilation failed")
    endif()
    file(GLOB model "${rtl_dir}/Vptm_device*.cpp")
    set(vinc "${META_VERILATOR_ROOT}/include")
    target_sources(metaHandshake PRIVATE ${model} "${vinc}/verilated.cpp" "${vinc}/verilated_threads.cpp")
    target_include_directories(metaHandshake PRIVATE "${rtl_dir}" "${vinc}" "${vinc}/vltstd")
    target_compile_definitions(metaHandshake PRIVATE META_PTM_RTL VL_TIME_CONTEXT)
endif()
