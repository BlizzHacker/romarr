cmake_minimum_required(VERSION 3.20)
project(RomarrRomMAbiSmoke LANGUAGES C CXX)

find_package(RomM CONFIG REQUIRED)
add_executable(romarr_romm_abi_smoke smoke.c)
target_link_libraries(romarr_romm_abi_smoke PRIVATE RomM::romm)
