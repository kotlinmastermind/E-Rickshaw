package com.vaisentra.mobility.driver.feature.auth

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vaisentra.mobility.driver.R
import com.vaisentra.mobility.driver.theme.DriverGoTheme

@Composable
fun DriverGoVerificationScreen(
    modifier: Modifier = Modifier,
    initialCode: String = "",
    codeLength: Int = 6,
    resendTimerText: String = "00:30",
    isVerifying: Boolean = false,
    canResend: Boolean = resendTimerText == "00:00",
    onVerifyClick: (String) -> Unit = {},
    onResendClick: () -> Unit = {},
    onChangeNumberClick: (() -> Unit)? = null,
) {
    // OTP digits stay in memory only and are not written into saved instance state.
    var code by remember { mutableStateOf(initialCode) }

    Column(
        modifier = modifier
            .fillMaxSize()
            .background(Color(0xFFFF5A26)),
    ) {
        Surface(
            modifier = Modifier
                .fillMaxWidth()
                .padding(top = 16.dp, start = 12.dp, end = 12.dp),
            shape = RoundedCornerShape(32.dp),
            color = Color(0xFFFAF7F5),
        ) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 20.dp, vertical = 24.dp),
            ) {
                Text(
                    text = stringResource(id = R.string.verification_code_title),
                    color = Color(0xFF4A443F),
                    fontSize = 16.sp,
                    fontWeight = FontWeight.Medium,
                )

                Spacer(modifier = Modifier.height(20.dp))

                OtpCodeInputRow(
                    code = code,
                    codeLength = codeLength,
                    onCodeChange = { newCode ->
                        if (!isVerifying && (newCode.length <= codeLength) && newCode.all { it.isDigit() }) {
                            code = newCode
                        }
                    },
                )

                Spacer(modifier = Modifier.height(20.dp))

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.Start,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        text = if (canResend) "Resend code" else stringResource(id = R.string.resend_code_in, resendTimerText),
                        color = if (canResend && !isVerifying) Color(0xFFFF5A26) else Color(0xFF6E6862),
                        fontSize = 14.sp,
                        fontWeight = if (canResend) FontWeight.Bold else FontWeight.Normal,
                        textDecoration = if (canResend) TextDecoration.Underline else TextDecoration.None,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.clickable(enabled = canResend && !isVerifying) { onResendClick() },
                    )
                }

                Spacer(modifier = Modifier.height(24.dp))

                Button(
                    onClick = { onVerifyClick(code) },
                    enabled = !isVerifying && code.length == codeLength,
                    modifier = Modifier
                        .fillMaxWidth()
                        .height(56.dp),
                    shape = RoundedCornerShape(20.dp),
                    colors = ButtonDefaults.buttonColors(
                        containerColor = Color(0xFF141210),
                        contentColor = Color.White,
                        disabledContainerColor = Color(0xFF6E6862),
                    ),
                ) {
                    Row(
                        horizontalArrangement = Arrangement.Center,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        if (isVerifying) {
                            CircularProgressIndicator(
                                modifier = Modifier.size(20.dp),
                                color = Color.White,
                                strokeWidth = 2.dp,
                            )
                            Spacer(modifier = Modifier.width(10.dp))
                            Text(
                                text = "Verifying...",
                                fontSize = 16.sp,
                                fontWeight = FontWeight.Bold,
                                color = Color.White,
                            )
                        } else {
                            Text(
                                text = stringResource(id = R.string.verify_button_text),
                                fontSize = 18.sp,
                                fontWeight = FontWeight.Bold,
                                color = Color.White,
                            )
                            Spacer(modifier = Modifier.width(8.dp))
                            Icon(
                                painter = painterResource(id = R.drawable.ic_check),
                                contentDescription = stringResource(id = R.string.verify_button_text),
                                tint = Color.White,
                                modifier = Modifier.size(20.dp),
                            )
                        }
                    }
                }

                if (onChangeNumberClick != null) {
                    Spacer(modifier = Modifier.height(16.dp))
                    Box(
                        modifier = Modifier.fillMaxWidth(),
                        contentAlignment = Alignment.Center,
                    ) {
                        Text(
                            text = "Change number",
                            color = if (!isVerifying) Color(0xFFFF5A26) else Color(0xFF6E6862),
                            fontSize = 14.sp,
                            fontWeight = FontWeight.SemiBold,
                            textDecoration = TextDecoration.Underline,
                            modifier = Modifier.clickable(enabled = !isVerifying) { onChangeNumberClick() },
                        )
                    }
                }
            }
        }

        Spacer(modifier = Modifier.weight(1f))
    }
}

@Composable
fun OtpCodeInputRow(
    code: String,
    codeLength: Int,
    onCodeChange: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    BasicTextField(
        value = code,
        onValueChange = onCodeChange,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.NumberPassword),
        decorationBox = {
            Row(
                modifier = modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                val activeIndex = code.length.coerceAtMost(codeLength - 1)
                for (i in 0 until codeLength) {
                    val digit = code.getOrNull(i)?.toString() ?: ""
                    val isActive = (i == activeIndex) && (code.length < codeLength)

                    Box(
                        modifier = Modifier
                            .weight(1f)
                            .height(58.dp)
                            .padding(horizontal = 3.dp)
                            .clip(RoundedCornerShape(16.dp))
                            .background(Color.White)
                            .border(
                                width = if (isActive) 2.dp else 1.dp,
                                color = if (isActive) Color(0xFF141210) else Color(0xFFE5E0DA),
                                shape = RoundedCornerShape(16.dp),
                            ),
                        contentAlignment = Alignment.Center,
                    ) {
                        Text(
                            text = digit,
                            fontSize = 24.sp,
                            fontWeight = FontWeight.Bold,
                            color = Color(0xFF141210),
                            textAlign = TextAlign.Center,
                        )
                    }
                }
            }
        },
    )
}

@Preview(showBackground = true)
@Composable
fun DriverGoVerificationScreenPreview() {
    DriverGoTheme {
        DriverGoVerificationScreen(
            initialCode = "482",
        )
    }
}
