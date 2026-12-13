# Include from the dsp56300 top-level project after add_subdirectory(source).
add_executable(metaTrace trace.cpp)
target_link_libraries(metaTrace PRIVATE dsp56kEmu)
add_executable(metaFcs fcs.cpp)
target_link_libraries(metaFcs PRIVATE dsp56kEmu)
add_executable(metaHandshake handshake.cpp)
target_link_libraries(metaHandshake PRIVATE dsp56kEmu)
