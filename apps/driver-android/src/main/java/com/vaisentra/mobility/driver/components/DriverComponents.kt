package com.vaisentra.mobility.driver.components

import android.graphics.Bitmap
import androidx.compose.foundation.Image
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vaisentra.mobility.driver.theme.*

@Composable
fun CockpitCard(
    modifier: Modifier = Modifier,
    glow: Boolean = false,
    backgroundColor: Color = PilotSurfaceElevated,
    borderColor: Color = if (glow) PilotOnlineGreen else PilotBorder,
    cornerRadius: Dp = 18.dp,
    content: @Composable ColumnScope.() -> Unit
) {
    val compactWidth = LocalConfiguration.current.screenWidthDp < 360
    Column(
        modifier = modifier
            .clip(RoundedCornerShape(cornerRadius))
            .background(backgroundColor)
            .border(if (glow) 1.5.dp else 1.dp, borderColor, RoundedCornerShape(cornerRadius))
            .padding(if (compactWidth) 12.dp else 16.dp),
        content = content
    )
}

@Composable
fun CockpitButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    isOutlined: Boolean = false,
    fillWidth: Boolean = true,
    backgroundColor: Color = if (isOutlined) Color.Transparent else PilotOnlineGreen,
    textColor: Color = if (isOutlined) PilotOnlineGreen else PilotCanvas,
    icon: String? = null
) {
    val compactWidth = LocalConfiguration.current.screenWidthDp < 360
    Button(
        onClick = onClick,
        enabled = enabled,
        modifier = modifier
            .then(if (fillWidth) Modifier.fillMaxWidth() else Modifier)
            .heightIn(min = 56.dp)
            .then(if (isOutlined) Modifier.border(1.dp, PilotOnlineGreen, RoundedCornerShape(16.dp)) else Modifier),
        shape = RoundedCornerShape(16.dp),
        contentPadding = PaddingValues(horizontal = if (compactWidth) 10.dp else 16.dp, vertical = 10.dp),
        colors = ButtonDefaults.buttonColors(
            containerColor = backgroundColor,
            disabledContainerColor = PilotCard
        )
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.Center
        ) {
            if (icon != null) {
                Text(text = icon, fontSize = 20.sp, modifier = Modifier.padding(end = 8.dp))
            }
            Text(
                text = text,
                color = if (enabled) textColor else PilotTextDim,
                fontSize = if (compactWidth) 14.sp else 15.sp,
                fontWeight = FontWeight.ExtraBold,
                letterSpacing = 0.5.sp,
                textAlign = TextAlign.Center,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis
            )
        }
    }
}

@Composable
fun CockpitBadge(
    text: String,
    backgroundColor: Color = OnlineGlow,
    textColor: Color = PilotOnlineGreen,
    modifier: Modifier = Modifier
) {
    Box(
        modifier = modifier
            .clip(RoundedCornerShape(8.dp))
            .background(backgroundColor)
            .padding(horizontal = 8.dp, vertical = 4.dp)
    ) {
        Text(
            text = text,
            color = textColor,
            fontSize = 11.sp,
            fontWeight = FontWeight.ExtraBold,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis
        )
    }
}

@Composable
fun CockpitTextField(
    value: String,
    onValueChange: (String) -> Unit,
    placeholder: String,
    modifier: Modifier = Modifier,
    label: String? = null,
    leadingIcon: String? = null,
    trailingText: String? = null,
    visualTransformation: VisualTransformation = VisualTransformation.None,
    keyboardOptions: KeyboardOptions = KeyboardOptions.Default
) {
    Column(modifier = modifier) {
        if (label != null) {
            Text(
                text = label,
                color = PilotTextMuted,
                fontSize = 12.sp,
                fontWeight = FontWeight.Bold,
                modifier = Modifier.padding(bottom = 6.dp)
            )
        }
        OutlinedTextField(
            value = value,
            onValueChange = onValueChange,
            placeholder = { Text(text = placeholder, color = PilotTextDim, fontSize = 14.sp) },
            leadingIcon = if (leadingIcon != null) {
                { Text(text = leadingIcon, fontSize = 16.sp) }
            } else null,
            trailingIcon = if (trailingText != null) {
                { Text(text = trailingText, color = PilotElectricCyan, fontSize = 12.sp, fontWeight = FontWeight.Bold) }
            } else null,
            visualTransformation = visualTransformation,
            keyboardOptions = keyboardOptions,
            singleLine = true,
            shape = RoundedCornerShape(14.dp),
            colors = OutlinedTextFieldDefaults.colors(
                focusedContainerColor = PilotSurface,
                unfocusedContainerColor = PilotSurface,
                focusedBorderColor = PilotBorderFocus,
                unfocusedBorderColor = PilotBorder,
                focusedTextColor = PilotTextWhite,
                unfocusedTextColor = PilotTextWhite
            ),
            modifier = Modifier.fillMaxWidth()
        )
    }
}

@Composable
@Suppress("UNUSED_PARAMETER")
fun CockpitHeader(
    title: String,
    subtitle: String? = null,
    onBack: (() -> Unit)? = null,
    actionIcon: String? = null,
    onAction: (() -> Unit)? = null
) {
    val compactWidth = LocalConfiguration.current.screenWidthDp < 360
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 12.dp, horizontal = if (compactWidth) 12.dp else 16.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = title,
                color = PilotTextWhite,
                fontSize = if (compactWidth) 15.sp else 17.sp,
                fontWeight = FontWeight.Bold,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis
            )
            if (subtitle != null) {
                Text(
                    text = subtitle,
                    color = PilotTextMuted,
                    fontSize = 11.sp,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis
                )
            }
        }

        if (actionIcon != null && onAction != null) {
            Box(
                modifier = Modifier
                    .size(40.dp)
                    .clip(CircleShape)
                    .background(PilotSurfaceElevated)
                    .clickable { onAction() },
                contentAlignment = Alignment.Center
            ) {
                Text(text = actionIcon, color = PilotTextWhite, fontSize = 16.sp)
            }
        }
    }
}

@Composable
fun DriverAvatar(
    bitmap: Bitmap? = null,
    size: Dp = 48.dp,
    modifier: Modifier = Modifier,
    onClick: (() -> Unit)? = null
) {
    Box(
        modifier = modifier
            .size(size)
            .clip(CircleShape)
            .background(Color(0xFF374151))
            .then(if (onClick != null) Modifier.clickable { onClick() } else Modifier),
        contentAlignment = Alignment.Center
    ) {
        if (bitmap != null) {
            Image(
                bitmap = bitmap.asImageBitmap(),
                contentDescription = "Driver Profile Photo",
                contentScale = ContentScale.Crop,
                modifier = Modifier.fillMaxSize()
            )
        } else {
            Canvas(modifier = Modifier.fillMaxSize()) {
                // Face skin tone background
                drawCircle(color = Color(0xFFE5C09B))
                // Hair
                drawArc(
                    color = Color(0xFF1F2937),
                    startAngle = 170f,
                    sweepAngle = 200f,
                    useCenter = true,
                    topLeft = Offset(-this.size.width * 0.05f, -this.size.height * 0.1f),
                    size = Size(this.size.width * 1.1f, this.size.height * 0.7f)
                )
                // Eyes
                drawCircle(color = Color(0xFF1F2937), radius = this.size.width * 0.04f, center = Offset(this.size.width * 0.38f, this.size.height * 0.45f))
                drawCircle(color = Color(0xFF1F2937), radius = this.size.width * 0.04f, center = Offset(this.size.width * 0.62f, this.size.height * 0.45f))
                // Beard / Smile
                drawArc(
                    color = Color(0xFF1F2937),
                    startAngle = 20f,
                    sweepAngle = 140f,
                    useCenter = false,
                    topLeft = Offset(this.size.width * 0.35f, this.size.height * 0.55f),
                    size = Size(this.size.width * 0.3f, this.size.height * 0.25f),
                    style = Stroke(width = 2.dp.toPx(), cap = StrokeCap.Round)
                )
                // Shirt
                drawArc(
                    color = Color(0xFF2563EB),
                    startAngle = 0f,
                    sweepAngle = 180f,
                    useCenter = true,
                    topLeft = Offset(0f, this.size.height * 0.75f),
                    size = Size(this.size.width, this.size.height * 0.5f)
                )
            }
        }
    }
}


