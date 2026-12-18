# Gson / Retrofit wire DTOs.
# JSON keys are explicit in @SerializedName; keep those fields but let R8
# remove unreachable DTOs and optimize/rename fields without changing wire keys.
-keepclassmembers,allowobfuscation class * {
    @com.google.gson.annotations.SerializedName <fields>;
}
-keep class com.google.gson.reflect.TypeToken { *; }
-keep class * extends com.google.gson.reflect.TypeToken { *; }

# These earnings fields intentionally use their Kotlin property names on the API wire.
-keepclassmembers class com.vaisentra.mobility.driver.data.DriverEarningsSummaryDto {
    *;
}

-keepattributes *Annotation*,Signature,InnerClasses,EnclosingMethod
-dontwarn okhttp3.**
-dontwarn okio.**
-keepclasseswithmembers class * {
    @retrofit2.http.* <methods>;
}
