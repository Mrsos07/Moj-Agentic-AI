repeat=5 لكل خلية (متوسط؛ p50/p95 للزمن). محاكاة معزولة — انظر note في الملفات.

### scheduled_normal / legacy / cold (route=legacy)
| المقياس | before | after | unified_nocache | legacy18_cache | التغيّر (after/before) |
|---|---|---|---|---|---|
| wall_p50 | 3812 | 1215 | 3617 | 1302 | -68% |
| wall_p95 | 5803 | 3087 | 5711 | 3644 | -47% |
| cpu_ms | 3199.6 | 771.2 | 3140.2 | 834.0 | -76% |
| peak_kb | 29192.8 | 29222.2 | 29188.0 | 29215.8 | +0% |
| llm_calls | 9.0 | 9.0 | 9.0 | 9.0 | +0% |
| tokens_in | 3369.0 | 3428.0 | 3428.0 | 3369.0 | +2% |
| x_reads | 5.0 | 5.0 | 5.0 | 5.0 | +0% |
| x_writes_simulated | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| search | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| memory_reads | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| agent_memory_reads | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| db_selects | 55.0 | 55.0 | 55.0 | 55.0 | +0% |
| db_writes | 16.0 | 16.0 | 16.0 | 16.0 | +0% |
| stage_count | 18.0 | 12.0 | 12.0 | 18.0 | -33% |
| phase_checkpoints | 18.0 | 12.0 | 12.0 | 18.0 | -33% |

النتائج متطابقة: نعم

### scheduled_normal / legacy / warm (route=legacy)
| المقياس | before | after | unified_nocache | legacy18_cache | التغيّر (after/before) |
|---|---|---|---|---|---|
| wall_p50 | 2981 | 786 | 2942 | 827 | -74% |
| wall_p95 | 3048 | 838 | 3068 | 901 | -73% |
| cpu_ms | 2355.8 | 293.2 | 2377.6 | 277.6 | -88% |
| peak_kb | 29257.6 | 29295.2 | 29249.0 | 29292.2 | +0% |
| llm_calls | 7.0 | 7.0 | 7.0 | 7.0 | +0% |
| tokens_in | 3737.0 | 3798.0 | 3798.0 | 3737.0 | +2% |
| x_reads | 0.0 | 0.0 | 0.0 | 0.0 | — |
| x_writes_simulated | 1.0 | 1.0 | 1.0 | 1.0 | +0% |
| search | 0.0 | 0.0 | 0.0 | 0.0 | — |
| memory_reads | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| agent_memory_reads | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| db_selects | 38.0 | 38.0 | 38.0 | 38.0 | +0% |
| db_writes | 15.0 | 15.0 | 15.0 | 15.0 | +0% |
| stage_count | 18.0 | 12.0 | 12.0 | 18.0 | -33% |
| phase_checkpoints | 18.0 | 12.0 | 12.0 | 18.0 | -33% |

النتائج متطابقة: نعم

### scheduled_normal / v2 / cold (route=normal)
| المقياس | before | after | unified_nocache | legacy18_cache | التغيّر (after/before) |
|---|---|---|---|---|---|
| wall_p50 | 3660 | 1237 | 3629 | 1233 | -66% |
| wall_p95 | 3701 | 1322 | 3640 | 1305 | -64% |
| cpu_ms | 2796.6 | 337.2 | 2624.4 | 374.6 | -88% |
| peak_kb | 30826.4 | 29335.8 | 30800.2 | 29338.2 | -5% |
| llm_calls | 8.0 | 8.0 | 8.0 | 8.0 | +0% |
| tokens_in | 2586.0 | 2586.0 | 2586.0 | 2586.0 | +0% |
| x_reads | 5.0 | 5.0 | 5.0 | 5.0 | +0% |
| x_writes_simulated | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| search | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| memory_reads | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| agent_memory_reads | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| db_selects | 55.0 | 55.0 | 55.0 | 55.0 | +0% |
| db_writes | 16.0 | 16.0 | 16.0 | 16.0 | +0% |
| stage_count | 18.0 | 12.0 | 12.0 | 18.0 | -33% |
| phase_checkpoints | 18.0 | 12.0 | 12.0 | 18.0 | -33% |

النتائج متطابقة: نعم

### scheduled_normal / v2 / warm (route=normal)
| المقياس | before | after | unified_nocache | legacy18_cache | التغيّر (after/before) |
|---|---|---|---|---|---|
| wall_p50 | 2980 | 838 | 2837 | 822 | -72% |
| wall_p95 | 2994 | 870 | 2885 | 878 | -71% |
| cpu_ms | 2340.4 | 249.8 | 2315.2 | 259.0 | -89% |
| peak_kb | 31564.4 | 29384.4 | 31571.2 | 29361.4 | -7% |
| llm_calls | 5.0 | 5.0 | 5.0 | 5.0 | +0% |
| tokens_in | 2125.0 | 2125.0 | 2125.0 | 2125.0 | +0% |
| x_reads | 0.0 | 0.0 | 0.0 | 0.0 | — |
| x_writes_simulated | 1.0 | 1.0 | 1.0 | 1.0 | +0% |
| search | 0.0 | 0.0 | 0.0 | 0.0 | — |
| memory_reads | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| agent_memory_reads | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| db_selects | 38.0 | 38.0 | 38.0 | 38.0 | +0% |
| db_writes | 15.0 | 15.0 | 15.0 | 15.0 | +0% |
| stage_count | 18.0 | 12.0 | 12.0 | 18.0 | -33% |
| phase_checkpoints | 18.0 | 12.0 | 12.0 | 18.0 | -33% |

النتائج متطابقة: نعم

### scheduled_quiet / legacy / cold (route=legacy)
| المقياس | before | after | unified_nocache | legacy18_cache | التغيّر (after/before) |
|---|---|---|---|---|---|
| wall_p50 | 2376 | 544 | 2292 | 544 | -77% |
| wall_p95 | 2531 | 606 | 2357 | 591 | -76% |
| cpu_ms | 2021.4 | 180.8 | 1921.6 | 183.8 | -91% |
| peak_kb | 31225.0 | 29382.8 | 31226.2 | 29364.8 | -6% |
| llm_calls | 3.0 | 3.0 | 3.0 | 3.0 | +0% |
| tokens_in | 1469.0 | 1528.0 | 1528.0 | 1469.0 | +4% |
| x_reads | 0.0 | 0.0 | 0.0 | 0.0 | — |
| x_writes_simulated | 0.0 | 0.0 | 0.0 | 0.0 | — |
| search | 0.0 | 0.0 | 0.0 | 0.0 | — |
| memory_reads | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| agent_memory_reads | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| db_selects | 25.0 | 25.0 | 25.0 | 25.0 | +0% |
| db_writes | 3.0 | 3.0 | 3.0 | 3.0 | +0% |
| stage_count | 18.0 | 12.0 | 12.0 | 18.0 | -33% |
| phase_checkpoints | 18.0 | 12.0 | 12.0 | 18.0 | -33% |

النتائج متطابقة: نعم

### scheduled_quiet / legacy / warm (route=legacy)
| المقياس | before | after | unified_nocache | legacy18_cache | التغيّر (after/before) |
|---|---|---|---|---|---|
| wall_p50 | 2446 | 485 | 2260 | 552 | -80% |
| wall_p95 | 2484 | 648 | 2287 | 598 | -74% |
| cpu_ms | 2037.0 | 205.8 | 1877.6 | 208.8 | -90% |
| peak_kb | 31230.6 | 29363.0 | 31221.6 | 29365.6 | -6% |
| llm_calls | 3.0 | 3.0 | 3.0 | 3.0 | +0% |
| tokens_in | 1469.0 | 1528.0 | 1528.0 | 1469.0 | +4% |
| x_reads | 0.0 | 0.0 | 0.0 | 0.0 | — |
| x_writes_simulated | 0.0 | 0.0 | 0.0 | 0.0 | — |
| search | 0.0 | 0.0 | 0.0 | 0.0 | — |
| memory_reads | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| agent_memory_reads | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| db_selects | 25.0 | 25.0 | 25.0 | 25.0 | +0% |
| db_writes | 3.0 | 3.0 | 3.0 | 3.0 | +0% |
| stage_count | 18.0 | 12.0 | 12.0 | 18.0 | -33% |
| phase_checkpoints | 18.0 | 12.0 | 12.0 | 18.0 | -33% |

النتائج متطابقة: نعم

### scheduled_quiet / v2 / cold (route=fast)
| المقياس | before | after | unified_nocache | legacy18_cache | التغيّر (after/before) |
|---|---|---|---|---|---|
| wall_p50 | 2342 | 499 | 2210 | 492 | -79% |
| wall_p95 | 2428 | 545 | 2343 | 532 | -78% |
| cpu_ms | 1977.6 | 193.2 | 1955.8 | 190.0 | -90% |
| peak_kb | 31315.0 | 29441.4 | 31306.2 | 29445.6 | -6% |
| llm_calls | 0.0 | 0.0 | 0.0 | 0.0 | — |
| tokens_in | 0.0 | 0.0 | 0.0 | 0.0 | — |
| x_reads | 0.0 | 0.0 | 0.0 | 0.0 | — |
| x_writes_simulated | 0.0 | 0.0 | 0.0 | 0.0 | — |
| search | 0.0 | 0.0 | 0.0 | 0.0 | — |
| memory_reads | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| agent_memory_reads | 1.0 | 1.0 | 1.0 | 1.0 | +0% |
| db_selects | 22.0 | 22.0 | 22.0 | 22.0 | +0% |
| db_writes | 3.0 | 3.0 | 3.0 | 3.0 | +0% |
| stage_count | 18.0 | 12.0 | 12.0 | 18.0 | -33% |
| phase_checkpoints | 18.0 | 12.0 | 12.0 | 18.0 | -33% |

النتائج متطابقة: نعم

### scheduled_quiet / v2 / warm (route=fast)
| المقياس | before | after | unified_nocache | legacy18_cache | التغيّر (after/before) |
|---|---|---|---|---|---|
| wall_p50 | 2319 | 461 | 2257 | 487 | -80% |
| wall_p95 | 2448 | 468 | 2482 | 616 | -81% |
| cpu_ms | 2002.8 | 174.6 | 2021.4 | 196.6 | -91% |
| peak_kb | 31304.6 | 29438.8 | 31295.8 | 29468.4 | -6% |
| llm_calls | 0.0 | 0.0 | 0.0 | 0.0 | — |
| tokens_in | 0.0 | 0.0 | 0.0 | 0.0 | — |
| x_reads | 0.0 | 0.0 | 0.0 | 0.0 | — |
| x_writes_simulated | 0.0 | 0.0 | 0.0 | 0.0 | — |
| search | 0.0 | 0.0 | 0.0 | 0.0 | — |
| memory_reads | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| agent_memory_reads | 1.0 | 1.0 | 1.0 | 1.0 | +0% |
| db_selects | 22.0 | 22.0 | 22.0 | 22.0 | +0% |
| db_writes | 3.0 | 3.0 | 3.0 | 3.0 | +0% |
| stage_count | 18.0 | 12.0 | 12.0 | 18.0 | -33% |
| phase_checkpoints | 18.0 | 12.0 | 12.0 | 18.0 | -33% |

النتائج متطابقة: نعم

### directed_link / legacy / cold (route=legacy)
| المقياس | before | after | unified_nocache | legacy18_cache | التغيّر (after/before) |
|---|---|---|---|---|---|
| wall_p50 | 3352 | 1193 | 3232 | 1109 | -64% |
| wall_p95 | 3433 | 1318 | 3240 | 1349 | -62% |
| cpu_ms | 2481.0 | 312.0 | 2530.6 | 334.0 | -87% |
| peak_kb | 32081.4 | 29520.8 | 32079.2 | 29519.6 | -8% |
| llm_calls | 7.0 | 7.0 | 7.0 | 7.0 | +0% |
| tokens_in | 2597.0 | 2656.0 | 2656.0 | 2597.0 | +2% |
| x_reads | 5.0 | 5.0 | 5.0 | 5.0 | +0% |
| x_writes_simulated | 3.0 | 3.0 | 3.0 | 3.0 | +0% |
| search | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| memory_reads | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| agent_memory_reads | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| db_selects | 53.0 | 53.0 | 53.0 | 53.0 | +0% |
| db_writes | 14.0 | 14.0 | 14.0 | 14.0 | +0% |
| stage_count | 18.0 | 12.0 | 12.0 | 18.0 | -33% |
| phase_checkpoints | 18.0 | 12.0 | 12.0 | 18.0 | -33% |

النتائج متطابقة: نعم

### directed_link / legacy / warm (route=legacy)
| المقياس | before | after | unified_nocache | legacy18_cache | التغيّر (after/before) |
|---|---|---|---|---|---|
| wall_p50 | 2852 | 977 | 2936 | 884 | -66% |
| wall_p95 | 3066 | 1010 | 3212 | 988 | -67% |
| cpu_ms | 2380.8 | 290.2 | 2343.4 | 281.0 | -88% |
| peak_kb | 31406.6 | 29560.0 | 31398.6 | 29560.2 | -6% |
| llm_calls | 6.0 | 6.0 | 6.0 | 6.0 | +0% |
| tokens_in | 3380.0 | 3439.0 | 3439.0 | 3380.0 | +2% |
| x_reads | 0.0 | 0.0 | 0.0 | 0.0 | — |
| x_writes_simulated | 3.0 | 3.0 | 3.0 | 3.0 | +0% |
| search | 1.0 | 1.0 | 1.0 | 1.0 | +0% |
| memory_reads | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| agent_memory_reads | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| db_selects | 44.0 | 44.0 | 44.0 | 44.0 | +0% |
| db_writes | 18.0 | 18.0 | 18.0 | 18.0 | +0% |
| stage_count | 18.0 | 12.0 | 12.0 | 18.0 | -33% |
| phase_checkpoints | 18.0 | 12.0 | 12.0 | 18.0 | -33% |

النتائج متطابقة: نعم

### directed_link / v2 / cold (route=deep)
| المقياس | before | after | unified_nocache | legacy18_cache | التغيّر (after/before) |
|---|---|---|---|---|---|
| wall_p50 | 3253 | 1243 | 3255 | 1052 | -62% |
| wall_p95 | 3366 | 1359 | 3458 | 1135 | -60% |
| cpu_ms | 2471.4 | 324.8 | 2518.4 | 321.6 | -87% |
| peak_kb | 31396.4 | 29569.4 | 31398.0 | 29563.2 | -6% |
| llm_calls | 6.0 | 6.0 | 6.0 | 6.0 | +0% |
| tokens_in | 1794.0 | 1794.0 | 1794.0 | 1794.0 | +0% |
| x_reads | 5.0 | 5.0 | 5.0 | 5.0 | +0% |
| x_writes_simulated | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| search | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| memory_reads | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| agent_memory_reads | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| db_selects | 55.0 | 55.0 | 55.0 | 55.0 | +0% |
| db_writes | 16.0 | 16.0 | 16.0 | 16.0 | +0% |
| stage_count | 18.0 | 12.0 | 12.0 | 18.0 | -33% |
| phase_checkpoints | 18.0 | 12.0 | 12.0 | 18.0 | -33% |

النتائج متطابقة: نعم

### directed_link / v2 / warm (route=deep)
| المقياس | before | after | unified_nocache | legacy18_cache | التغيّر (after/before) |
|---|---|---|---|---|---|
| wall_p50 | 2490 | 820 | 2477 | 633 | -67% |
| wall_p95 | 2538 | 1046 | 2714 | 737 | -59% |
| cpu_ms | 1931.0 | 249.6 | 2074.6 | 184.0 | -87% |
| peak_kb | 31412.8 | 29593.8 | 31404.0 | 29593.4 | -6% |
| llm_calls | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| tokens_in | 590.0 | 590.0 | 590.0 | 590.0 | +0% |
| x_reads | 0.0 | 0.0 | 0.0 | 0.0 | — |
| x_writes_simulated | 1.0 | 1.0 | 1.0 | 1.0 | +0% |
| search | 0.0 | 0.0 | 0.0 | 0.0 | — |
| memory_reads | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| agent_memory_reads | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| db_selects | 38.0 | 38.0 | 38.0 | 38.0 | +0% |
| db_writes | 15.0 | 15.0 | 15.0 | 15.0 | +0% |
| stage_count | 18.0 | 12.0 | 12.0 | 18.0 | -33% |
| phase_checkpoints | 18.0 | 12.0 | 12.0 | 18.0 | -33% |

النتائج متطابقة: نعم

### source_down / legacy / cold (route=legacy)
| المقياس | before | after | unified_nocache | legacy18_cache | التغيّر (after/before) |
|---|---|---|---|---|---|
| wall_p50 | 3432 | 1289 | 3424 | 1104 | -62% |
| wall_p95 | 3476 | 1304 | 3568 | 1135 | -62% |
| cpu_ms | 2643.4 | 362.2 | 2752.6 | 334.0 | -86% |
| peak_kb | 31423.2 | 29582.6 | 31422.0 | 29583.4 | -6% |
| llm_calls | 9.0 | 9.0 | 9.0 | 9.0 | +0% |
| tokens_in | 3369.0 | 3428.0 | 3428.0 | 3369.0 | +2% |
| x_reads | 5.0 | 5.0 | 5.0 | 5.0 | +0% |
| x_writes_simulated | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| search | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| memory_reads | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| agent_memory_reads | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| db_selects | 55.0 | 55.0 | 55.0 | 55.0 | +0% |
| db_writes | 16.0 | 16.0 | 16.0 | 16.0 | +0% |
| stage_count | 18.0 | 12.0 | 12.0 | 18.0 | -33% |
| phase_checkpoints | 18.0 | 12.0 | 12.0 | 18.0 | -33% |

النتائج متطابقة: نعم

### source_down / legacy / warm (route=legacy)
| المقياس | before | after | unified_nocache | legacy18_cache | التغيّر (after/before) |
|---|---|---|---|---|---|
| wall_p50 | 2873 | 842 | 2795 | 744 | -71% |
| wall_p95 | 2972 | 845 | 2964 | 843 | -72% |
| cpu_ms | 2333.8 | 246.4 | 2355.8 | 268.2 | -89% |
| peak_kb | 31468.8 | 29608.8 | 31439.0 | 29632.0 | -6% |
| llm_calls | 7.0 | 7.0 | 7.0 | 7.0 | +0% |
| tokens_in | 3737.0 | 3798.0 | 3798.0 | 3737.0 | +2% |
| x_reads | 0.0 | 0.0 | 0.0 | 0.0 | — |
| x_writes_simulated | 1.0 | 1.0 | 1.0 | 1.0 | +0% |
| search | 1.0 | 1.0 | 1.0 | 1.0 | +0% |
| memory_reads | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| agent_memory_reads | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| db_selects | 38.0 | 38.0 | 38.0 | 38.0 | +0% |
| db_writes | 15.0 | 15.0 | 15.0 | 15.0 | +0% |
| stage_count | 18.0 | 12.0 | 12.0 | 18.0 | -33% |
| phase_checkpoints | 18.0 | 12.0 | 12.0 | 18.0 | -33% |

النتائج متطابقة: نعم

### source_down / v2 / cold (route=normal)
| المقياس | before | after | unified_nocache | legacy18_cache | التغيّر (after/before) |
|---|---|---|---|---|---|
| wall_p50 | 3508 | 1280 | 3489 | 1061 | -64% |
| wall_p95 | 3584 | 1307 | 3685 | 1194 | -64% |
| cpu_ms | 2652.6 | 337.2 | 2752.6 | 287.0 | -87% |
| peak_kb | 31448.6 | 29608.0 | 31447.6 | 29619.4 | -6% |
| llm_calls | 8.0 | 8.0 | 8.0 | 8.0 | +0% |
| tokens_in | 2586.0 | 2586.0 | 2586.0 | 2586.0 | +0% |
| x_reads | 5.0 | 5.0 | 5.0 | 5.0 | +0% |
| x_writes_simulated | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| search | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| memory_reads | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| agent_memory_reads | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| db_selects | 55.0 | 55.0 | 55.0 | 55.0 | +0% |
| db_writes | 16.0 | 16.0 | 16.0 | 16.0 | +0% |
| stage_count | 18.0 | 12.0 | 12.0 | 18.0 | -33% |
| phase_checkpoints | 18.0 | 12.0 | 12.0 | 18.0 | -33% |

النتائج متطابقة: نعم

### source_down / v2 / warm (route=normal)
| المقياس | before | after | unified_nocache | legacy18_cache | التغيّر (after/before) |
|---|---|---|---|---|---|
| wall_p50 | 2895 | 798 | 2837 | 711 | -72% |
| wall_p95 | 2940 | 903 | 2874 | 754 | -69% |
| cpu_ms | 2299.6 | 249.4 | 2330.6 | 227.6 | -89% |
| peak_kb | 31489.6 | 29635.6 | 31460.2 | 29641.8 | -6% |
| llm_calls | 5.0 | 5.0 | 5.0 | 5.0 | +0% |
| tokens_in | 2125.0 | 2125.0 | 2125.0 | 2125.0 | +0% |
| x_reads | 0.0 | 0.0 | 0.0 | 0.0 | — |
| x_writes_simulated | 1.0 | 1.0 | 1.0 | 1.0 | +0% |
| search | 1.0 | 1.0 | 1.0 | 1.0 | +0% |
| memory_reads | 4.0 | 4.0 | 4.0 | 4.0 | +0% |
| agent_memory_reads | 2.0 | 2.0 | 2.0 | 2.0 | +0% |
| db_selects | 38.0 | 38.0 | 38.0 | 38.0 | +0% |
| db_writes | 15.0 | 15.0 | 15.0 | 15.0 | +0% |
| stage_count | 18.0 | 12.0 | 12.0 | 18.0 | -33% |
| phase_checkpoints | 18.0 | 12.0 | 12.0 | 18.0 | -33% |

النتائج متطابقة: نعم
